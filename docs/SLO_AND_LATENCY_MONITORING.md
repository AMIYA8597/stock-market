# NeuroQuant SLO, Latency & Saturation Monitoring

Tracks the Four Golden Signals (**latency P50/P95/P99, traffic, error rate, saturation**) per service so tail-latency regressions for slower users are detected immediately.

## Assets
- **Prometheus scrape config**: [prometheus.yml](file:///d:/work/stock-market/infrastructure/prometheus/prometheus.yml)
- **Recording rules (SLIs)**: [recording_rules.yml](file:///d:/work/stock-market/infrastructure/prometheus/recording_rules.yml)
- **Alert rules**: [alerts.yml](file:///d:/work/stock-market/infrastructure/prometheus/alerts.yml)
- **Grafana provisioning**: [datasources/prometheus.yml](file:///d:/work/stock-market/infrastructure/grafana/provisioning/datasources/prometheus.yml), [dashboards/dashboards.yml](file:///d:/work/stock-market/infrastructure/grafana/provisioning/dashboards/dashboards.yml)
- **Grafana SLO dashboard**: [neuroquant-slo-latency.json](file:///d:/work/stock-market/infrastructure/grafana/dashboards/neuroquant-slo-latency.json)
- **Deployment gate**: [deploy_health_gate.py](file:///d:/work/stock-market/scripts/deploy_health_gate.py)

## Alert Thresholds by Service

| Service | Signal | Warning | Critical | Window | Alert Name |
| --- | --- | --- | --- | --- | --- |
| `neuroquant-api` | P95 latency (per route) | `> 1.5s` | `> 2.5s` | `5m` | `HighApiLatencyP95` / `CriticalApiLatencyP95` |
| `neuroquant-api` | P99 latency (per route) | `> 2.5s` | `> 5.0s` | `5m` | `HighApiLatencyP99` / `CriticalApiLatencyP99` |
| `neuroquant-api` | HTTP 5xx error ratio | `> 1%` | `> 2%` | `3m` / `5m` | `ElevatedHttp5xxErrorRate` / `HighHttp5xxErrorRate` |
| `neuroquant-api` | In-flight saturation | `> 64` req | — | `2m` | `ApiSaturationInFlight` (80% of 80 concurrency) |
| `neuroquant-api` | Active WebSockets | `> 500` | — | `5m` | `WebSocketSaturation` |
| `neuroquant-api` | Background tasks | `> 50` | — | `5m` | `BackgroundTaskSaturation` |
| `neuroquant-api` | Cache hit ratio | `< 50%` | — | `15m` | `CacheHitRatioDegraded` |
| `neuroquant-gateway` | P95 / P99 latency | `P95 > 0.5s` | `P99 > 1.5s` | `5m` | `HighGatewayLatencyP95` / `HighGatewayLatencyP99` |
| `neuroquant-gateway` | HTTP 5xx error ratio | — | `> 2%` | `5m` | `GatewayHighErrorRate` |
| `neuroquant-gateway` | In-flight saturation | `> 64` req | — | `2m` | `GatewaySaturationInFlight` |
| `neuroquant-providers` | Upstream P95 latency | `> 5.0s` | — | `5m` | `HighProviderLatencyP95` |
| `neuroquant-providers` | Upstream error ratio | `> 10%` | — | `5m` | `ElevatedProviderErrorRate` |
| `neuroquant-worker` | DLQ depth saturation | `> 25` jobs | — | `5m` | `DlqBacklogSaturation` |

## Deployment Alignment
Cloud Run post-deploy soak checks in `.github/workflows/deploy-backend.yml` mirror these SLO thresholds (`max-p95-ms 2500`, `max-5xx-rate 0.01`, `max-error-rate 0.05`), automatically rolling back traffic to the previous stable revision if a release degrades tail latency or error rate.

For triage and mitigation commands, see [OPERATIONS_RUNBOOK.md](file:///d:/work/stock-market/docs/OPERATIONS_RUNBOOK.md).
