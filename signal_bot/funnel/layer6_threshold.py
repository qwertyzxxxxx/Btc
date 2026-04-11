"""
V10.8.8 — 第六层：推送阈值控制
Score >= 75 → 推送
Score < 75  → 仅记录（供进化引擎学习）
"""
import logging

logger = logging.getLogger(__name__)


class ThresholdFilter:

    def should_push(self, score: int, squeeze_alert: bool = False) -> bool:
        """
        返回 True = 应推送。
        规则：
          score >= PUSH_THRESHOLD (75) → 推送
          轧空触发且 score < SQUEEZE_MIN_SCORE → 不推（即使加分后刚过75）
        """
        from signal_bot.config import PUSH_THRESHOLD, SQUEEZE_MIN_SCORE
        if score < PUSH_THRESHOLD:
            return False
        if squeeze_alert and score < SQUEEZE_MIN_SCORE:
            return False
        return True

    def should_use_gemini(self, score: int) -> bool:
        """仅score>=85时才调用Gemini，节省API额度"""
        from signal_bot.config import GEMINI_MIN_SCORE
        return score >= GEMINI_MIN_SCORE
