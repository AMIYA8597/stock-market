# Reviewer / Viva Q&A

**"What is the accuracy?"**
At full coverage on the strictly chronological test window (`2023-06-01` to `2026-09-23`, $N = 7{,}402$), the RGS-Fusion model achieves [50.31%](./results/proposed/rgs_fusion.json) (one-sided 95% CI lower bound 49.35%, binomial $p = 0.3005$, AUC = 0.5115, Brier = 0.2509, MCC = 0.0153). By comparison, the three baselines on the 70/30 split ($N = 11{,}133$) achieve [49.23%](./results/baselines/Naive_Persistence.json) (Naive Persistence, $p = 0.9485$), [50.77%](./results/baselines/Reversal.json) (Reversal, $p = 0.0536$), and [50.43%](./results/baselines/Majority_Class.json) (Majority Class, $p = 0.1865$). Across top-$k$ confidence slices on RGS-Fusion, accuracy is 50.31% (100% coverage), 50.18% (50%), 51.15% (20%), 50.27% (10%), and 51.35% (5%). Under Learn-then-Test (LTT) risk control ($\alpha = 0.45$, $\delta = 0.10$), no finite threshold satisfied the target bound on the calibration split, resulting in $\tau^* = 1.0$ and 0.0% test coverage (honest full abstention).

**"What is the RR and net backtest performance?"**
Aggregated into an equal-weight daily portfolio over the real calendar span (`2023-06-01` to `2026-09-23`, 3.3128 calendar years, 823 trading days, 6,071 trades, avg 7.39 concurrent positions), the strategy recorded a [realised payoff ratio (RR) of 0.87](./results/backtest/metrics.json), a per-trade net win rate of 33.44%, and a profit factor of 0.44. Expectancy was -0.40% (-0.004035) per trade net of 0.44% (0.004382) mean round-trip NSE delivery costs, yielding gross Sharpe 0.543, net Sharpe -7.786, net CAGR -64.20%, and max drawdown -96.66%. Daily-horizon trading cannot overcome Indian delivery transaction friction without stronger signal or much lower turnover (weekly/monthly horizons).

**"Supervision details?"**
Supervised binary classification predicts next-day return direction ($r_{t+1} > 0$) across 9 liquid NSE equities (`BHARTIARTL.NS`, `HDFCBANK.NS`, `ICICIBANK.NS`, `INFY.NS`, `ITC.NS`, `KOTAKBANK.NS`, `RELIANCE.NS`, `SBIN.NS`, `TCS.NS`). Feature normalization and volatility-regime medians are fit strictly on training prefixes; splits are strictly chronological (`60/20/20` train/calibration/test for RGS-Fusion, `70/30` for baselines).

**"Does it beat prior published accuracy claims?"**
No — and that is the core honesty finding. On clean chronological evaluation (`P0_Clean`), logistic regression on lagged returns gets [50.67%](./results/leakage/inflation_table.csv) ($N = 37{,}107$, test window `2021-09-29` to `2026-09-23`). Random split (`P1`: 50.44%, -0.23 pp), full-sample scaling (`P2`: 50.74%, +0.07 pp), and shuffled 5-fold CV (`P3`: 50.83%, +0.16 pp) show minimal effect on weak daily return lags, whereas direct future leakage inflates accuracy massively: label-in-window (`P4`: 100.00%, **+49.33 pp**) and per-symbol same-day feature leakage via `groupby("symbol").shift(-1)` (`P6`: 99.82%, **+49.15 pp**, $N = 37{,}098$).

**"Why is it novel?"**
Rather than claiming unrealistic 80–90% accuracy, this study provides a fully reproducible NSE benchmark combining (i) real-CSV empirical leakage audits with strict per-symbol grouping, (ii) causal regime-gated multimodal modeling paired with LTT selective abstention that honestly outputs 0% coverage when risk bounds cannot be met, and (iii) calendar-time equal-weight portfolio backtesting net of exact Indian delivery costs.

**"Limitations?"**
Financial time series are not fully exchangeable, survivorship bias exists because free `yfinance` data omits delisted NSE stocks, the equity universe is small (9 large-cap NSE stocks), and the backtest uses daily close-to-close execution without intraday slippage modeling or short-margin constraints.

**"What did NOT work?"**
High-frequency daily turnover on 1-day direction predictions lost money heavily net of 0.44% round-trip NSE delivery costs (net Sharpe -7.786 despite gross Sharpe 0.543). RGS-Fusion did not achieve statistically significant accuracy over the naive Reversal baseline ($p = 0.3005$ vs. $0.0536$), and LTT appropriately refused to trade ($\tau^* = 1.0$, 0% coverage). Previously, a cross-stock rolling bug in P6 masked same-day leakage (`np.roll` across date-interleaved symbols), and sequential trade compounding overstated the backtest horizon as ~24.1 years instead of 3.31 calendar years; both bugs have been fixed and all results regenerated.
