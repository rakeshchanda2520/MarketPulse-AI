"use client";
import { useEffect, useRef } from "react";
import {
  CandlestickSeries, ColorType, createChart, HistogramSeries, LineSeries, type IChartApi, type Time,
} from "lightweight-charts";
import type { Bar } from "@/lib/api";

const COLORS = ["#0f172a", "#2563eb", "#16a34a", "#dc2626", "#9333ea", "#ea580c", "#0891b2", "#ca8a04", "#db2777", "#4b5563"];

function useChart(build: (chart: IChartApi) => void, deps: unknown[]) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "white" }, textColor: "#475569", attributionLogo: true },
      grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#f1f5f9" } },
      rightPriceScale: { borderColor: "#e2e8f0" },
      timeScale: { borderColor: "#e2e8f0" },
    });
    build(chart);
    // autoSize measures the container asynchronously; refit whenever the width changes so bars fill it.
    const fit = () => chart.timeScale().fitContent();
    chart.timeScale().subscribeSizeChange(fit);
    fit();
    return () => { chart.timeScale().unsubscribeSizeChange(fit); chart.remove(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return ref;
}

function sma(bars: Bar[], n: number) {
  const out: { time: Time; value: number }[] = [];
  let sum = 0;
  bars.forEach((b, i) => {
    sum += b.close;
    if (i >= n) sum -= bars[i - n].close;
    if (i >= n - 1) out.push({ time: b.time as Time, value: sum / n });
  });
  return out;
}

/** Candles + volume + SMA 50/200. Raw NSE prices (not adjusted for splits/bonuses). */
export function PriceChart({ bars }: { bars: Bar[] }) {
  const ref = useChart((chart) => {
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: "#16a34a", downColor: "#dc2626", borderVisible: false, wickUpColor: "#16a34a", wickDownColor: "#dc2626",
    });
    candles.setData(bars.map((b) => ({ ...b, time: b.time as Time })));
    const volume = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" } });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    volume.setData(bars.map((b) => ({
      time: b.time as Time, value: b.volume, color: b.close >= b.open ? "#bbf7d0" : "#fecaca",
    })));
    for (const [n, color] of [[50, "#2563eb"], [200, "#9333ea"]] as const) {
      if (bars.length >= n) chart.addSeries(LineSeries, { color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false })
        .setData(sma(bars, n));
    }
  }, [bars]);
  return <div ref={ref} className="h-80 w-full" />;
}

/** Rebased (=100) performance lines for several symbols. */
export function CompareChart({ data }: { data: Record<string, { series: { time: string; value: number }[] }> }) {
  const ref = useChart((chart) => {
    Object.entries(data).forEach(([, d], i) => {
      chart.addSeries(LineSeries, { color: COLORS[i % COLORS.length], lineWidth: 2, priceLineVisible: false })
        .setData(d.series.map((p) => ({ time: p.time as Time, value: p.value })));
    });
  }, [data]);
  return <div ref={ref} className="h-64 w-full" />;
}

export const seriesColor = (i: number) => COLORS[i % COLORS.length];

const IST_OFFSET = 5.5 * 3600;   // the chart shows UTC; shift so the axis reads Indian market time

/** Today's 5-minute path as % change from the previous close (from MarketPulse's own snapshots). */
export function IntradayChart({ points }: { points: { time: string; ret: number }[] }) {
  const ref = useChart((chart) => {
    const up = (points.at(-1)?.ret ?? 0) >= 0;
    chart.applyOptions({ timeScale: { timeVisible: true, secondsVisible: false } });
    chart.addSeries(LineSeries, { color: up ? "#16a34a" : "#dc2626", lineWidth: 2, priceFormat: { type: "percent" } })
      .setData(points.map((p) => ({ time: (Date.parse(p.time) / 1000 + IST_OFFSET) as Time, value: p.ret * 100 })));
  }, [points]);
  return <div ref={ref} className="h-48 w-full" />;
}
