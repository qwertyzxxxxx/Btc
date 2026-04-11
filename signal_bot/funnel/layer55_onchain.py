"""
V10.8.8 — 第5.5层：链上深度验证（新增核心层）
位置：CryptoQuant宏观门控之后、推送阈值之前。
功能：通过5项链上指标为信号动态加减分，输出置信度标签。
严重背离可降分10~20分；强支撑可加分7~10分。
任何子项失败均静默跳过，不中断整体流程。
"""
import logging

logger = logging.getLogger(__name__)


class OnChainValidator:
    """
    CryptoQuant链上深度验证器
    五项指标：交易所净流量 / 巨鲸比例 / 矿工流向(BTC) / 稳定币流入 / SOPR
    """

    def validate(self, symbol: str, direction: str, score: int,
                 cq_feed) -> dict:
        """
        返回：{
          adjusted_score: int,     链上验证后的调整分数
          onchain_label: str,      置信度标签（🟢/🟡/🔴）
          confidence: str,         HIGH/MED/LOW
          deduction: int,          扣分合计
          bonus: int,              加分合计
          details: [str],          详细说明列表
        }
        """
        from signal_bot.config import (
            TOTAL_MAX_SCORE,
            ONCHAIN_WHALE_RATIO_HIGH,
            ONCHAIN_EXCHANGE_INFLOW_WARN,
            ONCHAIN_STABLECOIN_SURGE_PCT,
            ONCHAIN_MINER_FLOW_WARN,
        )
        deduction = 0
        bonus     = 0
        details   = []
        coin      = symbol.replace("USDT", "")

        # ── 1. 交易所净流量验证 ──────────────────────────────
        try:
            netflow = cq_feed.get_exchange_netflow(coin.lower(), hours=1)
            if netflow is not None:
                if direction == "LONG" and netflow > ONCHAIN_EXCHANGE_INFLOW_WARN:
                    deduction += 15
                    details.append(f"⚠️ 交易所1H净流入{netflow:.0f}{coin}，抛压风险")
                elif direction == "LONG" and netflow < -1000:
                    bonus += 8
                    details.append(f"✅ 净流出{abs(netflow):.0f}{coin}，巨鲸囤币")
                elif direction == "SHORT" and netflow > ONCHAIN_EXCHANGE_INFLOW_WARN:
                    bonus += 10
                    details.append(f"✅ 大量流入交易所，验证做空逻辑")
        except Exception as e:
            logger.debug(f"[Layer55-1] {symbol} 净流量验证失败: {e}")

        # ── 2. 巨鲸比例检测（Exchange Whale Ratio）──────────
        try:
            whale_ratio = cq_feed.get_exchange_whale_ratio(coin.lower())
            if whale_ratio is not None:
                if whale_ratio > ONCHAIN_WHALE_RATIO_HIGH:
                    if direction == "LONG":
                        deduction += 10
                        details.append(f"⚠️ 巨鲸比例{whale_ratio:.2f}，警惕砸盘")
                    else:
                        bonus += 5
                        details.append(f"✅ 巨鲸比例高，空头逻辑验证")
        except Exception as e:
            logger.debug(f"[Layer55-2] {symbol} 巨鲸比例失败: {e}")

        # ── 3. 矿工→交易所流量（仅BTC）─────────────────────
        if coin.upper() == "BTC":
            try:
                miner_flow = cq_feed.get_miner_to_exchange_flow(hours=4)
                if miner_flow and miner_flow > ONCHAIN_MINER_FLOW_WARN:
                    if direction == "LONG":
                        deduction += 8
                        details.append(f"⚠️ 矿工4H向交易所转入{miner_flow:.0f}BTC，卖压")
            except Exception as e:
                logger.debug(f"[Layer55-3] BTC矿工流量失败: {e}")

        # ── 4. 稳定币流入检测（买盘子弹）────────────────────
        try:
            stable_surge = cq_feed.get_stablecoin_inflow_change()
            if stable_surge and stable_surge > ONCHAIN_STABLECOIN_SURGE_PCT:
                if direction == "LONG":
                    bonus += 10
                    details.append(f"💰 稳定币流入增加{stable_surge*100:.0f}%，买盘充裕")
        except Exception as e:
            logger.debug(f"[Layer55-4] {symbol} 稳定币检测失败: {e}")

        # ── 5. SOPR验证（仅BTC/ETH）─────────────────────────
        if coin.upper() in ["BTC", "ETH"]:
            try:
                sopr = cq_feed.get_sopr(coin.lower())
                if sopr:
                    if sopr < 1.0 and direction == "LONG":
                        bonus += 7
                        details.append(f"✅ SOPR={sopr:.3f}<1，亏损卖出接近尾声")
                    elif sopr > 1.05 and direction == "SHORT":
                        bonus += 7
                        details.append(f"✅ SOPR={sopr:.3f}>1，获利了结压力大")
            except Exception as e:
                logger.debug(f"[Layer55-5] {symbol} SOPR失败: {e}")

        # ── 计算调整后分数 ────────────────────────────────────
        adjusted = max(0, min(TOTAL_MAX_SCORE, score - deduction + bonus))

        # ── 置信度评级 ────────────────────────────────────────
        if deduction == 0 and bonus >= 10:
            confidence    = "HIGH"
            onchain_label = "🟢 链上验证：强支撑"
        elif deduction <= 8:
            confidence    = "MED"
            onchain_label = "🟡 链上验证：中性"
        else:
            confidence    = "LOW"
            onchain_label = f"🔴 链上验证：背离（-{deduction}分）"

        return {
            "adjusted_score": adjusted,
            "onchain_label":  onchain_label,
            "confidence":     confidence,
            "deduction":      deduction,
            "bonus":          bonus,
            "details":        details,
        }
