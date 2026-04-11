"""
V10.8.4 — 数据总线 (Data Bus)
CoinGlass 爆仓热力图 · CryptoQuant 链上意图
单一接入点，所有链路故障均软降级，不影响主系统。
"""
import requests, time, statistics
from .common import PROXIES, COINGLASS_KEY, CRYPTOQUANT_KEY, now_bjt

# ══════════════════════════════════════════════════════════════
# 常量
# ══════════════════════════════════════════════════════════════
CG_BASE   = "https://open-api-v4.coinglass.com"   # CoinGlass v4
CQ_BASE   = "https://api.cryptoquant.com/v1"       # CryptoQuant v1

SHORT_CLUSTER_THRESHOLD = 20_000_000   # $20M 空单强平簇触发轧空预警
PRICE_RANGE_PCT         = 0.03         # 价格上方 3% 区间内
DUMP_FUNDING_GATE       = 0.001        # 资金费率 > 0.1% → DUMP警戒
SSR_LOW_PERCENTILE      = 20           # SSR 低于历史 20%分位 → 稳定币子弹充足
FLOW_HOURS_REQUIRED     = 4            # BTC 连续净流出 4H → 严禁空单

# ══════════════════════════════════════════════════════════════
# 内部 HTTP 工具
# ══════════════════════════════════════════════════════════════
def _cg_get(path: str, params: dict = None) -> dict | None:
    """CoinGlass API GET，含密钥头和错误处理"""
    if not COINGLASS_KEY:
        return None
    try:
        r = requests.get(
            f"{CG_BASE}{path}",
            params=params or {},
            headers={"coinglassSecret": COINGLASS_KEY},
            proxies=PROXIES,
            timeout=12,
        )
        if r.status_code == 200:
            data = r.json()
            if data.get("code") == "0" or data.get("success"):
                return data.get("data") or data
            print(f"  [CoinGlass] API错误: {data.get('msg','?')[:60]}", flush=True)
        else:
            print(f"  [CoinGlass] HTTP {r.status_code}", flush=True)
    except Exception as e:
        print(f"  [CoinGlass] 请求失败: {str(e)[:60]}", flush=True)
    return None


def _cq_get(path: str, params: dict = None) -> dict | None:
    """CryptoQuant API GET，含 Bearer 头和错误处理"""
    if not CRYPTOQUANT_KEY:
        return None
    try:
        r = requests.get(
            f"{CQ_BASE}{path}",
            params=params or {},
            headers={"Authorization": f"Bearer {CRYPTOQUANT_KEY}"},
            proxies=PROXIES,
            timeout=15,
        )
        if r.status_code == 200:
            return r.json()
        print(f"  [CryptoQuant] HTTP {r.status_code}: {r.text[:60]}", flush=True)
    except Exception as e:
        print(f"  [CryptoQuant] 请求失败: {str(e)[:60]}", flush=True)
    return None


# ══════════════════════════════════════════════════════════════
# ① CoinGlass — 爆仓热力图（ALTCOIN 轧空预警）
# ══════════════════════════════════════════════════════════════
def get_liquidation_heatmap(symbol: str, current_price: float) -> dict:
    """
    抓取 CoinGlass /api/futures/liquidation/heatmap。
    分析价格上方 3% 区间内空单强平簇总量。

    返回:
      squeeze_alert   bool   价格上方 3% 内空单簇 > $20M
      short_cluster   float  空单簇总量（USD）
      dump_defense    bool   DUMP防御模式激活（资金费>0.1% + 大OI）
      linked          bool   API链路是否正常
      desc            str    描述文字
    """
    base = symbol.replace("USDT", "").replace("/", "")

    raw = _cg_get("/api/futures/liquidation/heatmap", {
        "symbol":   base,
        "timeType": "1",   # 24H
    })

    if raw is None:
        return {
            "squeeze_alert": False,
            "short_cluster": 0,
            "dump_defense":  False,
            "linked":        False,
            "desc":          "CoinGlass链路不可用",
        }

    # 解析热力图数据
    # 格式：列表，每项 {"price": float, "liqAmount": float, "side": "short"/"long"}
    items = raw if isinstance(raw, list) else raw.get("liqList", [])
    if not items and isinstance(raw, dict):
        # 备用字段名
        items = raw.get("data", raw.get("list", []))

    upper_bound = current_price * (1 + PRICE_RANGE_PCT)
    lower_bound = current_price * (1 - PRICE_RANGE_PCT)

    short_cluster = 0.0
    long_cluster  = 0.0

    for item in items:
        if not isinstance(item, dict):
            continue
        p = float(item.get("price", item.get("liqPrice", 0)) or 0)
        amt = float(item.get("liqAmount", item.get("amount", 0)) or 0)
        side = str(item.get("side", "")).lower()

        # 空单强平在价格上方（做多被轧，轧空则看空单）
        if current_price < p <= upper_bound:
            if "short" in side or side == "":
                short_cluster += amt
        elif lower_bound <= p < current_price:
            if "long" in side or side == "":
                long_cluster += amt

    squeeze_alert = short_cluster > SHORT_CLUSTER_THRESHOLD

    if squeeze_alert:
        desc = (f"🚀 [轧空预警] 价格上方3%内空单强平簇 "
                f"${short_cluster/1e6:.1f}M（>{SHORT_CLUSTER_THRESHOLD/1e6:.0f}M触发）")
    elif short_cluster > 0:
        desc = f"CoinGlass: 上方空单簇 ${short_cluster/1e6:.2f}M（未达阈值）"
    else:
        desc = "CoinGlass: 热力图无显著强平簇"

    return {
        "squeeze_alert": squeeze_alert,
        "short_cluster": round(short_cluster, 0),
        "long_cluster":  round(long_cluster, 0),
        "dump_defense":  False,   # 由 check_dump_defense() 单独设置
        "linked":        True,
        "desc":          desc,
    }


def check_dump_defense(funding_rate: float, oi_surge: bool) -> dict:
    """
    DUMP防御模式判断：资金费率 > 0.1% 且持仓量暴增 → 激活。
    funding_rate: 原始浮点（如 0.001 = 0.1%）
    """
    active = funding_rate > DUMP_FUNDING_GATE and oi_surge
    if active:
        desc = (f"🛑 DUMP防御激活：资金费率={funding_rate*100:.3f}% + OI暴增")
    elif funding_rate > DUMP_FUNDING_GATE:
        desc = f"⚠️ 资金费率偏高={funding_rate*100:.3f}%，OI未确认"
    else:
        desc = ""
    return {
        "dump_defense": active,
        "funding_rate": funding_rate,
        "oi_surge":     oi_surge,
        "desc":         desc,
    }


# ══════════════════════════════════════════════════════════════
# ② CryptoQuant — 交易所净流量（MAJOR 轨道 BTC 流出守卫）
# ══════════════════════════════════════════════════════════════
def get_btc_exchange_flow(hours: int = 6) -> dict:
    """
    抓取 CryptoQuant BTC 交易所净流量（exchange-flows/netflow）。
    连续 {FLOW_HOURS_REQUIRED} 根 1H 净流出 → 严禁空单。

    返回:
      outflow_guard   bool   True = 净流出守卫激活，严禁 BTC 空单
      net_flow        float  最近1H净流量（正=流入，负=流出）
      consecutive_out int    连续净流出H数
      linked          bool   API链路是否正常
      desc            str    描述文字
    """
    raw = _cq_get("/btc/exchange-flows/netflow", {
        "window": "hour",
        "limit":  str(hours + 2),
    })

    if raw is None:
        return {
            "outflow_guard":    False,
            "net_flow":         0,
            "consecutive_out":  0,
            "linked":           False,
            "desc":             "CryptoQuant链路不可用",
        }

    # CryptoQuant 返回格式：{"status": "ok", "result": {"data": [...], "window": "hour"}}
    try:
        items = (raw.get("result") or {}).get("data", [])
        if not items:
            items = raw.get("data", raw if isinstance(raw, list) else [])

        # 取最近 N 条，降序（最新在前）
        items = sorted(items, key=lambda x: x.get("date", x.get("datetime", "")), reverse=True)
        flows = [float(x.get("netflow_total", x.get("value", 0)) or 0) for x in items[:hours]]

        consecutive_out = 0
        for f in flows:
            if f < 0:
                consecutive_out += 1
            else:
                break

        outflow_guard = consecutive_out >= FLOW_HOURS_REQUIRED
        net_flow = flows[0] if flows else 0

        if outflow_guard:
            desc = (f"🔒 BTC持续净流出 {consecutive_out}H（≥{FLOW_HOURS_REQUIRED}H），"
                    f"即使价格阴跌严禁做空！")
        elif consecutive_out > 0:
            desc = f"BTC净流出 {consecutive_out}H（未达{FLOW_HOURS_REQUIRED}H门槛）"
        else:
            desc = f"BTC净流入/中性（最近1H={net_flow:+,.0f} BTC）"

        return {
            "outflow_guard":   outflow_guard,
            "net_flow":        round(net_flow, 2),
            "consecutive_out": consecutive_out,
            "flows":           [round(f, 2) for f in flows],
            "linked":          True,
            "desc":            desc,
        }

    except Exception as e:
        print(f"  [CryptoQuant] 解析净流量失败: {e}", flush=True)
        return {
            "outflow_guard":   False,
            "net_flow":        0,
            "consecutive_out": 0,
            "linked":          True,
            "desc":            f"数据解析异常: {str(e)[:40]}",
        }


# ══════════════════════════════════════════════════════════════
# ③ CryptoQuant — 鲸鱼比例（Whale Ratio）
# ══════════════════════════════════════════════════════════════
def get_whale_ratio() -> dict:
    """
    鲸鱼比例：前10笔大额流入 / 总流入。
    > 0.85 → 鲸鱼主导（谨慎，可能砸盘）
    < 0.5  → 散户主导（踩踏风险）
    """
    raw = _cq_get("/btc/exchange-flows/whale-ratio", {
        "window": "hour",
        "limit":  "3",
    })

    if raw is None:
        return {"ratio": 0.0, "signal": "数据平稳", "linked": False}

    try:
        items = (raw.get("result") or {}).get("data", [])
        if not items:
            items = raw.get("data", [])
        if not items:
            return {"ratio": 0.0, "signal": "数据平稳", "linked": True}

        latest = sorted(items, key=lambda x: x.get("date", ""), reverse=True)[0]
        ratio  = float(latest.get("whale_ratio", latest.get("value", 0)) or 0)

        if ratio > 0.85:
            signal = "鲸鱼加仓"
        elif ratio < 0.50:
            signal = "散户踩踏"
        else:
            signal = "数据平稳"

        return {
            "ratio":  round(ratio, 3),
            "signal": signal,
            "linked": True,
            "desc":   f"鲸鱼比例={ratio:.2%}（{signal}）",
        }
    except Exception as e:
        return {"ratio": 0.0, "signal": "数据平稳", "linked": True,
                "desc": f"解析异常:{str(e)[:30]}"}


# ══════════════════════════════════════════════════════════════
# ④ CryptoQuant — 稳定币供应比率 (SSR)
# ══════════════════════════════════════════════════════════════
def get_ssr() -> dict:
    """
    SSR = BTC市值 / 稳定币总供应。
    历史低位（<20%分位）→ 稳定币子弹充足，激活长线买入奖励。
    """
    raw = _cq_get("/btc/market-data/ssr", {
        "window": "day",
        "limit":  "90",
    })

    if raw is None:
        return {"ssr": 0, "long_bonus": False, "percentile": 50, "linked": False,
                "desc": "CryptoQuant SSR链路不可用"}

    try:
        items = (raw.get("result") or {}).get("data", [])
        if not items:
            items = raw.get("data", [])
        if not items:
            return {"ssr": 0, "long_bonus": False, "percentile": 50, "linked": True,
                    "desc": "SSR数据为空"}

        values = [float(x.get("ssr", x.get("value", 0)) or 0) for x in items if x.get("ssr") or x.get("value")]
        if not values:
            return {"ssr": 0, "long_bonus": False, "percentile": 50, "linked": True,
                    "desc": "SSR值解析为空"}

        current = values[-1]
        sorted_vals = sorted(values)
        rank = sorted_vals.index(min(sorted_vals, key=lambda x: abs(x - current)))
        percentile = int(rank / len(sorted_vals) * 100)

        long_bonus = percentile <= SSR_LOW_PERCENTILE

        if long_bonus:
            desc = (f"💰 SSR历史低位（{percentile}%分位={current:.2f}），"
                    f"稳定币充裕，激活长线买入奖励！")
        else:
            desc = f"SSR={current:.2f}（{percentile}%分位，中性）"

        return {
            "ssr":        round(current, 3),
            "percentile": percentile,
            "long_bonus": long_bonus,
            "linked":     True,
            "desc":       desc,
        }
    except Exception as e:
        return {"ssr": 0, "long_bonus": False, "percentile": 50, "linked": True,
                "desc": f"SSR解析异常:{str(e)[:40]}"}


# ══════════════════════════════════════════════════════════════
# ⑤ 链路健康检测（18:00 报告用）
# ══════════════════════════════════════════════════════════════
def check_api_health() -> dict:
    """
    快速 ping 两条 API 链路，返回实时状态。
    用于 18:00 审计报告的 [数据源状态] 板块。
    """
    cg_ok, cq_ok = False, False
    cg_msg, cq_msg = "", ""

    # CoinGlass — 用 BTC 轻量请求探针
    if COINGLASS_KEY:
        try:
            r = requests.get(
                f"{CG_BASE}/api/futures/liquidation/heatmap",
                params={"symbol": "BTC", "timeType": "1"},
                headers={"coinglassSecret": COINGLASS_KEY},
                proxies=PROXIES,
                timeout=10,
            )
            cg_ok  = r.status_code == 200
            cg_msg = f"HTTP {r.status_code}"
        except Exception as e:
            cg_msg = str(e)[:40]
    else:
        cg_msg = "密钥未配置"

    # CryptoQuant — 用 SSR 轻量请求探针
    if CRYPTOQUANT_KEY:
        try:
            r = requests.get(
                f"{CQ_BASE}/btc/market-data/ssr",
                params={"window": "day", "limit": "1"},
                headers={"Authorization": f"Bearer {CRYPTOQUANT_KEY}"},
                proxies=PROXIES,
                timeout=10,
            )
            cq_ok  = r.status_code == 200
            cq_msg = f"HTTP {r.status_code}"
        except Exception as e:
            cq_msg = str(e)[:40]
    else:
        cq_msg = "密钥未配置"

    return {
        "coinglass": {"ok": cg_ok, "msg": cg_msg},
        "cryptoquant": {"ok": cq_ok, "msg": cq_msg},
        "ts": now_bjt().strftime("%Y-%m-%d %H:%M"),
    }
