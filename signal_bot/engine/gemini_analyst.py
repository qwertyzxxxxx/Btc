"""
V10.8.8 — 核心引擎：Gemini AI 裁判
仅在 score >= 85 时触发（由 layer6 的 should_use_gemini() 控制）。
模型固定：gemini-2.5-flash-lite（其他模型会404或超时）。
失败时直接跳过，不阻断信号流程。
"""
import os, sys, requests, logging

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _get_proxies() -> dict:
    raw = os.environ.get("PROXY_URL", "").strip()
    if not raw:
        return {}
    if not raw.startswith("http"):
        parts = raw.split(":")
        if len(parts) == 4:
            h, p, u, pw = parts
            raw = f"http://{u}:{pw}@{h}:{p}"
    return {"http": raw, "https": raw}


class GeminiAnalyst:
    """
    Gemini 2.5 Flash Lite 信号裁判。
    输出：{"approved": bool, "reason": str, "outlook": str}
    """

    MODEL = "gemini-2.5-flash-lite"
    URL   = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{MODEL}:generateContent"
    )

    def __init__(self):
        self._key     = os.environ.get("GEMINI_API_KEY", "")
        self._proxies = _get_proxies()

    def judge(self, signal_info: dict) -> dict:
        """
        signal_info 包含：symbol, track, direction, score, signals, onchain, cq_bonus
        返回：{"approved": bool, "reason": str, "outlook": str}
        """
        if not self._key:
            logger.debug("[Gemini] 未配置GEMINI_API_KEY，跳过裁判")
            return {"approved": True, "reason": "未配置AI", "outlook": ""}

        direction_cn = "做多" if signal_info.get("direction") == "LONG" else "做空"
        signals_text = "\n".join(signal_info.get("signals", []))
        onchain      = signal_info.get("onchain", {})
        prompt = (
            f"你是专业加密货币量化交易裁判，请评估以下信号是否值得入场：\n\n"
            f"标的：{signal_info.get('symbol')} | 轨道：{signal_info.get('track')} "
            f"| 方向：{direction_cn} | 综合评分：{signal_info.get('score')}/115\n\n"
            f"触发信号：\n{signals_text}\n\n"
            f"链上状态：{onchain.get('onchain_label','')} | "
            f"置信度：{onchain.get('confidence','MED')}\n"
            f"链上详情：{'; '.join(onchain.get('details',[]))}\n\n"
            f"宏观背景：{signal_info.get('cq_bonus','')}\n\n"
            f"请从以下角度评估：\n"
            f"1. 信号组合质量（技术面+链上面）\n"
            f"2. 当前市场风险（宏观/流动性）\n"
            f"3. 最终裁决：PASS（入场）或 REJECT（放弃）\n\n"
            "仅输出JSON，格式：{\"decision\":\"PASS或REJECT\","
            "\"reason\":\"一句话理由(50字内)\","
            "\"outlook\":\"短线展望(30字内)\"}"
        )

        try:
            r = requests.post(
                f"{self.URL}?key={self._key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                proxies=self._proxies,
                timeout=30,
            )
            r.raise_for_status()
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            # 解析JSON（Gemini有时会加代码块）
            import json, re
            match = re.search(r'\{.*\}', text, re.DOTALL)
            if match:
                result = json.loads(match.group())
                approved = result.get("decision", "PASS") == "PASS"
                return {
                    "approved": approved,
                    "reason":   result.get("reason", ""),
                    "outlook":  result.get("outlook", ""),
                }
        except Exception as e:
            logger.debug(f"[Gemini] 裁判失败（跳过）: {str(e)[:80]}")

        # 失败时默认通过（不因AI故障阻断信号）
        return {"approved": True, "reason": "AI裁判不可用，默认通过", "outlook": ""}

    def daily_outlook(self, macro_state: dict) -> str:
        """生成每日AI市场展望（日报用）"""
        if not self._key:
            return "AI展望：未配置API Key"
        cq = macro_state.get("onchain", {}) if macro_state else {}
        prompt = (
            f"当前宏观状态：{macro_state}\n"
            f"链上数据：{cq}\n"
            f"请用2~3句话（中文）给出今日加密货币市场简短展望，重点关注BTC方向和风险。"
        )
        try:
            r = requests.post(
                f"{self.URL}?key={self._key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                proxies=self._proxies,
                timeout=30,
            )
            r.raise_for_status()
            return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()[:200]
        except Exception as e:
            logger.debug(f"[Gemini] 日报展望失败: {e}")
            return "AI展望：数据获取中"
