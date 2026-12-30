"""Sentiment Analyzer — Fetches headlines and analyzes sentiment with FinBERT."""

from __future__ import annotations

import logging
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from app.core.circuit_breaker import (
    CircuitOpenError,
    get_circuit_breaker,
    is_trip_worthy_http_status,
)

logger = logging.getLogger(__name__)

# How long a Google News scrape result is reused for the same query before
# re-fetching. Without this, scrape_google_news() ran live on every single
# prediction request with no caching at all - the one place in this codebase
# that genuinely hit an external HTTPS endpoint synchronously per request.
_NEWS_CACHE_TTL_SECONDS = 900  # 15 minutes


class FinBERTSentimentAnalyzer:
    """Singleton sentiment analyzer using ProsusAI/finbert on CPU."""

    _instance = None

    def __new__(cls, *args: Any, **kwargs: Any) -> FinBERTSentimentAnalyzer:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        self.vader = None
        self._initialized = getattr(self, "_initialized", False)
        # Guarded like _initialized above: __init__ re-runs on every
        # FinBERTSentimentAnalyzer() call even though __new__ returns the
        # same singleton, so an unguarded `self._news_cache = {}` here would
        # wipe the cache on every call and defeat its purpose.
        if not hasattr(self, "_news_cache"):
            self._news_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def get_stock_sentiment(self, symbol: str, headlines: list[dict]) -> float:
        """Calculate average sentiment score for a list of headlines."""
        if not headlines:
            return 0.0

        texts = [h["text"] for h in headlines]
        results = self.analyze_sentiment_batch(texts)

        scores = []
        for res in results:
            # Positive contributes +1, Negative contributes -1
            score = res.get("positive", 0.0) - res.get("negative", 0.0)
            scores.append(score)

        return sum(scores) / len(scores)

    def initialize(self) -> None:
        if self._initialized:
            return

        self.fast_mode = False
        try:
            from transformers import AutoModelForSequenceClassification, AutoTokenizer

            logger.info("Initializing FinBERT model...")
            self.tokenizer = AutoTokenizer.from_pretrained("ProsusAI/finbert")
            self.model = AutoModelForSequenceClassification.from_pretrained("ProsusAI/finbert")
            self.model.eval()
            self._initialized = True
            logger.info("FinBERT model initialized successfully.")
        except Exception as e:
            logger.error(f"Failed to load FinBERT model: {e}")
            # No lexicon/heuristic fallback: a missing model means sentiment is
            # genuinely unavailable, not neutral. Callers must handle this
            # explicit failure rather than receive a fabricated score.
            raise RuntimeError(f"Canonical sentiment analyzer FinBERT failed to load: {e}") from e

    def analyze_sentiment_batch(self, texts: list[str]) -> list[dict[str, float]]:
        if not texts:
            return []

        if not self._initialized:
            self.initialize()

        try:
            import torch

            batch_size = 32
            results = []

            for i in range(0, len(texts), batch_size):
                batch_texts = texts[i : i + batch_size]
                inputs = self.tokenizer(
                    batch_texts, return_tensors="pt", truncation=True, padding=True, max_length=512
                )
                with torch.no_grad():
                    outputs = self.model(**inputs)
                    probs = torch.softmax(outputs.logits, dim=-1).tolist()

                for p in probs:
                    results.append(
                        {
                            "positive": float(p[0]),
                            "negative": float(p[1]),
                            "neutral": float(p[2]),
                        }
                    )
            return results
        except Exception as e:
            logger.error(f"Sentiment inference failed: {e}")
            raise RuntimeError(f"Canonical sentiment inference failed: {e}")

    def analyze_sentiment(self, text: str) -> dict[str, float]:
        return self.analyze_sentiment_batch([text])[0]

    def _resolve_google_news_url(self, url: str) -> str:
        """Resolve Google News redirect URLs."""
        if not url.startswith("https://news.google.com"):
            return url

        breaker = get_circuit_breaker("news:resolve", failure_threshold=5, recovery_timeout_seconds=60.0)
        try:
            breaker.ensure_allowed()
        except CircuitOpenError:
            return url

        try:
            import httpx

            from app.core.telemetry import format_traceparent

            with httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(3.0, connect=2.0, read=3.0, pool=2.0),
                headers={"traceparent": format_traceparent()},
            ) as client:
                response = client.get(url)
                if is_trip_worthy_http_status(response.status_code):
                    breaker.record_failure(f"HTTP {response.status_code}")
                else:
                    breaker.record_success()
                return str(response.url)
        except Exception as e:
            breaker.record_failure(e)
            logger.warning(f"Failed to resolve URL {url}: {e}")
            return url

    def scrape_market_news(self) -> list[dict[str, Any]]:
        """Scrape market-wide headlines from public RSS feeds."""
        breaker = get_circuit_breaker("news:rss", failure_threshold=4, recovery_timeout_seconds=60.0)
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            logger.warning("Market news RSS skipped (circuit open): %s", exc)
            return []

        feeds = [
            (
                "Economic Times",
                "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
            ),
            ("Moneycontrol", "https://www.moneycontrol.com/rss/MCmarkets.xml"),
        ]

        headlines = []
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        any_succeeded = False
        last_exc: Exception | None = None

        for source_name, url in feeds:
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=5) as response:
                    xml_data = response.read()

                root = ET.fromstring(xml_data)  # nosec B314
                for item in root.findall(".//item")[:25]:
                    title = item.find("title")
                    pub_date = item.find("pubDate")
                    link = item.find("link")

                    if title is not None and title.text:
                        text = title.text.strip()
                        date_str = pub_date.text if pub_date is not None else ""
                        link_str = link.text if link is not None else ""
                        headlines.append(
                            {"text": text, "date": date_str, "url": link_str, "source": source_name}
                        )
                any_succeeded = True
            except Exception as e:
                last_exc = e
                logger.warning(
                    f"No sentiment tilt this cycle: Failed to parse XML/scrape headlines from {url}: {e}"
                )

        if any_succeeded:
            breaker.record_success()
        elif last_exc is not None:
            breaker.record_failure(last_exc)

        # Dedupe by text
        seen = set()
        unique_headlines = []
        for h in headlines:
            if h["text"] not in seen:
                seen.add(h["text"])
                unique_headlines.append(h)

        return unique_headlines

    def scrape_google_news(self, query: str) -> list[dict[str, Any]]:
        """Scrape headlines from Google News RSS for a specific query.

        Cached per query for _NEWS_CACHE_TTL_SECONDS - headline-level news
        doesn't change meaningfully minute to minute, and without this,
        every prediction request for a popular symbol re-scraped Google
        News synchronously, adding real latency and risking a live rate
        limit / block during any burst of traffic.
        """
        cached = self._news_cache.get(query)
        if cached is not None:
            cached_at, headlines = cached
            if time.monotonic() - cached_at < _NEWS_CACHE_TTL_SECONDS:
                return headlines

        breaker = get_circuit_breaker("news:google_rss", failure_threshold=4, recovery_timeout_seconds=60.0)
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            logger.warning("Google News RSS skipped (circuit open): %s", exc)
            # Graceful degradation: return stale cached headlines if present, else empty.
            return cached[1] if cached is not None else []

        from urllib.parse import quote

        encoded_query = quote(query)
        url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-IN&gl=IN&ceid=IN:en"

        headlines = []
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        succeeded = False
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=5) as response:
                xml_data = response.read()

            root = ET.fromstring(xml_data)  # nosec B314
            for item in root.findall(".//item")[:25]:
                title = item.find("title")
                pub_date = item.find("pubDate")
                link = item.find("link")

                if title is not None and title.text:
                    text = title.text.strip()
                    # Clean up " - SourceName" suffix often added by Google News
                    text = re.sub(r"\s+-\s+[^-\n]+$", "", text)

                    date_str = pub_date.text if pub_date is not None else ""
                    link_str = link.text if link is not None else ""
                    headlines.append(
                        {
                            "text": text,
                            "date": date_str,
                            "url": link_str,
                            "source": "Google News",
                        }
                    )
            succeeded = True
            breaker.record_success()
        except Exception as e:
            breaker.record_failure(e)
            logger.warning(
                f"No sentiment tilt this cycle: Failed to scrape Google News for {query}: {e}"
            )

        # Only cache a successful scrape (even if it legitimately found zero
        # headlines) - never cache a transient failure, or every call for
        # the next 15 minutes would keep returning empty after the network
        # issue clears.
        if succeeded:
            self._news_cache[query] = (time.monotonic(), headlines)
        elif cached is not None:
            return cached[1]

        return headlines
