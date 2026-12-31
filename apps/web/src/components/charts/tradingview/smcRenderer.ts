import { type IChartApi, type UTCTimestamp, LineSeries } from 'lightweight-charts';
import { type IndicatorResult } from "@/utils/indicators";
import { type PriceBar, toUtcTimestamp } from "@/utils/chartFormatters";

function toBarTime(value: number | string): UTCTimestamp {
  if (typeof value === "number") {
    return (value > 1e12 ? Math.floor(value / 1000) : Math.floor(value)) as UTCTimestamp;
  }
  return toUtcTimestamp(value);
}

export function drawSMC(
  mainChart: IChartApi,
  indResults: IndicatorResult,
  bars: PriceBar[],
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  addedSeries: any[]
) {
  if (!indResults.smc) return;

  // 1. Order Blocks
  indResults.smc.orderBlocks.forEach((ob, idx) => {
    const color = ob.type === "bullish" ? "rgba(0, 230, 118, 0.45)" : "rgba(255, 59, 92, 0.45)";
    const label = ob.type === "bullish" ? `Bull OB ${idx+1}` : `Bear OB ${idx+1}`;
    const topSeries = mainChart.addSeries(LineSeries, { color, lineWidth: 1, lineStyle: 1, priceLineVisible: false, title: label });
    const bottomSeries = mainChart.addSeries(LineSeries, { color, lineWidth: 1, lineStyle: 1, priceLineVisible: false });
    
    const lastBar = bars[bars.length - 1];
    if (lastBar) {
      const startTime = toBarTime(ob.startTime);
      const endTime = toUtcTimestamp(lastBar.timestamp);
      if (startTime < endTime) {
        topSeries.setData([
          { time: startTime, value: ob.top },
          { time: endTime, value: ob.top }
        ]);
        bottomSeries.setData([
          { time: startTime, value: ob.bottom },
          { time: endTime, value: ob.bottom }
        ]);
      }
    }

    addedSeries.push(topSeries);
    addedSeries.push(bottomSeries);
  });

  // 2. Fair Value Gaps
  indResults.smc.fairValueGaps.forEach((fvg, idx) => {
    const color = fvg.type === "bullish" ? "rgba(255, 179, 0, 0.35)" : "rgba(156, 39, 176, 0.35)";
    const label = fvg.type === "bullish" ? `Bull FVG ${idx+1}` : `Bear FVG ${idx+1}`;
    const topSeries = mainChart.addSeries(LineSeries, { color, lineWidth: 1, lineStyle: 2, priceLineVisible: false, title: label });
    const bottomSeries = mainChart.addSeries(LineSeries, { color, lineWidth: 1, lineStyle: 2, priceLineVisible: false });

    const lastBar = bars[bars.length - 1];
    if (lastBar) {
      const startTime = toBarTime(fvg.time);
      const endTime = toUtcTimestamp(lastBar.timestamp);
      if (startTime < endTime) {
        topSeries.setData([
          { time: startTime, value: fvg.top },
          { time: endTime, value: fvg.top }
        ]);
        bottomSeries.setData([
          { time: startTime, value: fvg.bottom },
          { time: endTime, value: fvg.bottom }
        ]);
      }
    }

    addedSeries.push(topSeries);
    addedSeries.push(bottomSeries);
  });

  // 3. Liquidity Zones
  indResults.smc.liquidityZones.forEach((liq) => {
    const color = liq.type === "bsl" ? "rgba(245, 0, 87, 0.4)" : "rgba(0, 229, 255, 0.4)";
    const style = liq.isSwept ? 2 : 0; // Swept is dashed, active is solid
    const title = liq.type === "bsl" ? "BSL" : "SSL";
    
    const lineSeries = mainChart.addSeries(LineSeries, {
      color,
      lineWidth: 1,
      lineStyle: style,
      priceLineVisible: false,
      title,
    });

    const lastBar = bars[bars.length - 1];
    if (lastBar) {
      const startTime = toBarTime(liq.time);
      const endTime = toUtcTimestamp(lastBar.timestamp);
      if (startTime < endTime) {
        lineSeries.setData([
          { time: startTime, value: liq.level },
          { time: endTime, value: liq.level }
        ]);
      }
    }

    addedSeries.push(lineSeries);
  });
}
