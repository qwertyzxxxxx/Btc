"""
ai_analyst.py — Gemini AI 分析层
作为 learner 和 hunter 的叠加层，所有调用都包含网络/解析容错，
任何失败都回落到默认行为，绝不阻断主流程。
"""
import os
import re
import json
import logging
import requests

log = logging.getLogger(__name__)

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/"
    "models/gemini-2.0-flash:generateContent"
)


class AIAnalyst:

    def __init__(self):
        self.key = os.getenv("GEMINI_API_KEY", "")
        if not self.key:
            log.warning("[ai] GEMINI_API_KEY 未配置，AI 分析将退化为默认值")

    # ── 底层调用 ────────────────────────────────────────
    def _call(self, prompt: str, max_tokens: int = 1000,
              timeout: int = 30) -> str | None:
        if not self.key:
            return None
        try:
            r = requests.post(
                f"{GEMINI_URL}?key={self.key}",
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "maxOutputTokens": max_tokens,
                    },
                },
                timeout=timeout,
            )
            data = r.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except Exception as e:
            log.warning(f"[ai] Gemini 调用失败: {e}")
            return None

    @staticmethod
    def _strip_json(raw: str) -> str:
        """去 markdown 围栏 + 抓第一个 {...} 块（容忍前后闲聊文本）"""
        s = raw.strip().replace("```json", "").replace("```", "").strip()
        m = re.search(r"\{.*\}", s, re.DOTALL)
        return m.group(0) if m else s

    # ══════════════════════════════════════
    # 一、周报 AI 解读
    # ══════════════════════════════════════
    def analyze_weekly_stats(self, stats: dict) -> str:
        prompt = f"""
你是一个加密货币量化交易系统的分析师。
根据以下本周信号数据，用简洁的中文写出3-5句分析结论。
重点说：哪里做得好，哪里有问题，下周应该注意什么。
不要废话，直接说结论。

本周数据：
{json.dumps(stats, ensure_ascii=False, indent=2)}

直接输出分析文字，不要任何格式符号。
"""
        return self._call(prompt) or "AI分析暂时不可用"

    # ══════════════════════════════════════
    # 二、信号实时质量判断
    # ══════════════════════════════════════
    def judge_signal(self, signal: dict, history_stats: dict) -> dict:
        prompt = f"""
你是加密货币合约交易信号审核员。
根据以下信号数据和历史胜率，判断这个信号是否值得推送。

当前信号：
{json.dumps(signal, ensure_ascii=False, indent=2)}

历史同类信号表现：
{json.dumps(history_stats, ensure_ascii=False, indent=2)}

严格按JSON格式回答，不要任何其他内容：
{{
  "approved": true或false,
  "confidence": 0到100的整数,
  "reason": "一句话说明原因（中文）",
  "position_advice": "重仓30%" 或 "标准仓15%" 或 "轻仓5%" 或 "观望"
}}

判断标准：
- 历史同类信号胜率>70% → 倾向approved=true
- 当前是历史高发时段（周一二/北京17-18点）→ confidence+10
- 盈亏比>2.5 → confidence+10
- 止损<1% → confidence+10
- 连续3次LOSS后 → confidence-20
- 样本<10个 → confidence-15（数据不足）
"""
        # 信号判断走短超时（10s），避免拖慢扫描
        raw = self._call(prompt, max_tokens=400, timeout=10)
        default = {
            "approved": True,
            "confidence": 60,
            "reason": "AI不可用，按默认规则通过",
            "position_advice": "轻仓5%",
        }
        if not raw:
            return default
        try:
            return json.loads(self._strip_json(raw))
        except Exception:
            log.warning("[ai] judge_signal 解析失败，回落默认值")
            return {**default, "reason": "AI解析失败，按默认规则通过"}

    # ══════════════════════════════════════
    # 三、参数调整建议
    # ══════════════════════════════════════
    def suggest_param_changes(self, analysis: dict, current_params: dict) -> dict:
        prompt = f"""
你是量化交易系统的参数优化专家。
根据以下系统表现数据，建议参数调整方案。
每次调整幅度不超过20%，必须保守。

当前系统表现：
{json.dumps(analysis, ensure_ascii=False, indent=2)}

当前参数：
{json.dumps(current_params, ensure_ascii=False, indent=2)}

严格按JSON格式回答：
{{
  "changes": [
    {{
      "param": "参数名",
      "current": 当前值,
      "suggested": 建议值,
      "reason": "调整原因（一句话）",
      "confidence": 0到100
    }}
  ],
  "summary": "整体建议（两句话）",
  "risk_warning": "需要注意的风险"
}}

规则：
- 只有confidence>70的建议才值得执行
- 样本<20个的维度不建议调整
- 参数范围限制：
  ALT_RR_MIN: 1.2到3.0
  MAJOR_EMA_DIST: 0.005到0.03
  ALT_PUMP_TP1: 0.08到0.25
  ALT_PUMP_RSI_MIN: 55到75
  ALT_DUMP_RSI_MAX: 30到55
"""
        raw = self._call(prompt)
        default = {"changes": [], "summary": "AI不可用", "risk_warning": ""}
        if not raw:
            return default
        try:
            return json.loads(self._strip_json(raw))
        except Exception:
            log.warning("[ai] suggest_param_changes 解析失败")
            return {"changes": [], "summary": "AI解析失败", "risk_warning": ""}

    # ══════════════════════════════════════
    # 四、异常诊断
    # ══════════════════════════════════════
    def diagnose_anomaly(self, anomaly_type: str, data: dict) -> str:
        prompt = f"""
交易信号系统出现异常，请用2-3句话给出诊断和建议。
语气要简洁直接，不要废话。

异常类型：{anomaly_type}
相关数据：{json.dumps(data, ensure_ascii=False)}

直接输出诊断文字。
"""
        return self._call(prompt, max_tokens=300) or "AI诊断暂时不可用"
