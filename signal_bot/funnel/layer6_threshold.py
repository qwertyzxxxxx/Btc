"""
V10.9.5 — 第六层：推送阈值控制
Score >= 60 → 推送（激进模式）
  60~79 → [⚠️ 弱信号/观察位]
  ≥ 80  → [🔥 强信号/狙击位]
Score < 60  → 仅记录（供进化引擎学习）
Gemini 裁判：仅 score >= 75 才调用（强信号专属）
"""
import logging

logger = logging.getLogger(__name__)


class ThresholdFilter:

    def should_push(self, score: int, squeeze_alert: bool = False) -> bool:
        """
        返回 True = 应推送。
        规则（V10.9.5）：
          score >= PUSH_THRESHOLD (60) → 推送
          轧空触发且 score < SQUEEZE_MIN_SCORE → 不推（轧空信号质量门控）
        """
        from signal_bot.config import PUSH_THRESHOLD, SQUEEZE_MIN_SCORE
        if score < PUSH_THRESHOLD:
            return False
        if squeeze_alert and score < SQUEEZE_MIN_SCORE:
            return False
        return True

    def should_use_gemini(self, score: int) -> bool:
        """score>=75才调用Gemini（强信号裁判，节省API额度）"""
        from signal_bot.config import GEMINI_MIN_SCORE
        return score >= GEMINI_MIN_SCORE

    def get_signal_label(self, score: int) -> str:
        """V10.9.5 信号强度标签"""
        from signal_bot.config import SIGNAL_STRONG_SCORE, SIGNAL_WEAK_SCORE
        if score >= SIGNAL_STRONG_SCORE:
            return "🔥 强信号 / 狙击位"
        elif score >= SIGNAL_WEAK_SCORE:
            return "⚠️ 弱信号 / 观察位"
        return ""
