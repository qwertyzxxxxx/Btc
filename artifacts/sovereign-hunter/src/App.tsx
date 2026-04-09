import { useEffect, useState } from "react";
import { Router as WouterRouter, Switch, Route } from "wouter";

function StatusDot({ active }: { active: boolean }) {
  return (
    <span className="relative flex h-3 w-3">
      {active && (
        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-yellow-400 opacity-75" />
      )}
      <span
        className={`relative inline-flex rounded-full h-3 w-3 ${active ? "bg-yellow-400" : "bg-gray-600"}`}
      />
    </span>
  );
}

function StatCard({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-xl border border-border bg-card p-5">
      <p className="text-xs text-muted-foreground uppercase tracking-widest mb-1">{label}</p>
      <p className="text-2xl font-bold text-foreground">{value}</p>
      {sub && <p className="text-xs text-muted-foreground mt-1">{sub}</p>}
    </div>
  );
}

function Home() {
  const [uptime, setUptime] = useState(0);
  const [time, setTime] = useState(new Date());

  useEffect(() => {
    const t = setInterval(() => {
      setUptime((u) => u + 1);
      setTime(new Date());
    }, 1000);
    return () => clearInterval(t);
  }, []);

  const fmt = (s: number) => {
    const h = Math.floor(s / 3600).toString().padStart(2, "0");
    const m = Math.floor((s % 3600) / 60).toString().padStart(2, "0");
    const sec = (s % 60).toString().padStart(2, "0");
    return `${h}:${m}:${sec}`;
  };

  return (
    <div className="min-h-screen bg-background text-foreground flex flex-col">
      <header className="border-b border-border px-6 py-4 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="text-2xl">⚔️</span>
          <div>
            <h1 className="font-bold text-lg leading-tight">Sovereign Hunter V5.0</h1>
            <p className="text-xs text-muted-foreground">Iron Law Executor · 铁律执行官</p>
          </div>
        </div>
        <div className="flex items-center gap-2 text-sm text-yellow-400 font-medium">
          <StatusDot active={true} />
          <span>LIVE</span>
        </div>
      </header>

      <main className="flex-1 px-6 py-8 max-w-3xl mx-auto w-full space-y-6">
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          <StatCard label="状态" value="在线" sub="24/7 运行中" />
          <StatCard label="本次在线" value={fmt(uptime)} sub="持续监控" />
          <StatCard label="UTC 时间" value={time.toISOString().slice(11, 19)} sub={time.toISOString().slice(0, 10)} />
          <StatCard label="初始资金" value="5000U" sub="USDT 期货" />
        </div>

        <div className="rounded-xl border border-border bg-card p-5 space-y-4">
          <h2 className="font-semibold text-sm uppercase tracking-widest text-muted-foreground">四猎场架构</h2>
          <div className="space-y-3">
            {[
              { cls: "类1", targets: "BTC / ETH / SOL", role: "加密市场大盘强弱 · 压舱石" },
              { cls: "类2", targets: "SNDK / QQQ", role: "美股科技 · 宏观风险偏好" },
              { cls: "类3", targets: "XAUT (黄金)", role: "贵金属避险信号" },
              { cls: "类4", targets: "Vol > $50M 合约榜", role: "热点猎场 · Alpha 候选" },
            ].map((r) => (
              <div key={r.cls} className="flex items-start gap-4">
                <span className="text-xs font-mono bg-secondary text-secondary-foreground rounded px-2 py-0.5 mt-0.5 shrink-0">
                  {r.cls}
                </span>
                <div>
                  <p className="text-sm font-medium">{r.targets}</p>
                  <p className="text-xs text-muted-foreground">{r.role}</p>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-border bg-card p-5 space-y-3">
          <h2 className="font-semibold text-sm uppercase tracking-widest text-muted-foreground">铁律协议</h2>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
            {[
              ["评分 ≥ 95", "自动下单 · Auto Execute"],
              ["评分 90–94", "猎杀指令推送 · 需确认"],
              ["评分 75–89", "影子仓位记录"],
              ["评分 < 75", "跳过 · Skip"],
              ["日亏 ≥ 250U", "自动休眠守卫"],
              ["巡检节奏", "00:00 / 06:00 / 12:00 / 18:00 BJ"],
            ].map(([k, v]) => (
              <div key={k} className="flex justify-between gap-2 border border-border rounded-lg px-3 py-2">
                <span className="text-muted-foreground">{k}</span>
                <span className="text-foreground font-medium text-right">{v}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-yellow-500/30 bg-yellow-500/5 p-4 text-xs text-yellow-400/80 leading-relaxed">
          本系统为量化信号系统，所有信号仅供参考。交易有风险，入市须谨慎。
          Signals are for informational purposes only. Trade at your own risk.
        </div>
      </main>

      <footer className="border-t border-border px-6 py-3 text-xs text-muted-foreground text-center">
        Sovereign Hunter V5.0 · Deployed on Replit Reserved VM · Powered by Gemini AI + Binance Futures
      </footer>
    </div>
  );
}

export default function App() {
  return (
    <WouterRouter base={import.meta.env.BASE_URL?.replace(/\/$/, "") ?? ""}>
      <Switch>
        <Route path="/" component={Home} />
        <Route>
          <div className="min-h-screen flex items-center justify-center">
            <p className="text-muted-foreground">404 — Not found</p>
          </div>
        </Route>
      </Switch>
    </WouterRouter>
  );
}
