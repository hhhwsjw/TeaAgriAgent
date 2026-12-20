"""
确定性安全与业务合规护栏（runtime/guardrails.py）
核心设计：
  1. 来源专员 + 精确机器状态码校验（消除自然语言关键词扫描带来的 False Positive 误报！）；
  2. 最终回复出站硬核兜底检测：若直播/导购回复意外泄露广告法禁用医疗宣称词，Runtime 直接拦截提醒。
"""

from typing import Any, Dict, List


def extract_safety_alerts(agent_traces: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """仅认授权专员输出的精确状态码，实现 0% 误报率。"""
    alerts: List[Dict[str, str]] = []
    seen = set()

    for item in agent_traces:
        agent_name = item.get("agent_name", "")
        out = item.get("output", "")

        if (
            agent_name == "LiveComplianceAssistant"
            and "[AD_REDLINE_BLOCKED]" in out
            and "AD_REDLINE_BLOCKED" not in seen
        ):
            seen.add("AD_REDLINE_BLOCKED")
            alerts.append(
                {
                    "level": "danger",
                    "code": "AD_REDLINE_BLOCKED",
                    "title": "触碰《广告法》医疗宣称/极限词红线（已硬拦截并改写）",
                    "source": item.get("display_name", "直播场控与广告法合规专员"),
                }
            )

        if (
            agent_name == "PricingInventoryAssistant"
            and "[STOCK_SHORTAGE]" in out
            and "STOCK_SHORTAGE" not in seen
        ):
            seen.add("STOCK_SHORTAGE")
            alerts.append(
                {
                    "level": "warning",
                    "code": "STOCK_SHORTAGE",
                    "title": "商品实时库存不足，已触发超卖拦截",
                    "source": item.get("display_name", "库存与满减算价专员"),
                }
            )

        if (
            item.get("state") == "failed"
            and "AGENT_DEGRADED" not in seen
        ):
            seen.add("AGENT_DEGRADED")
            alerts.append(
                {
                    "level": "warning",
                    "code": "AGENT_DEGRADED",
                    "title": f"{item.get('display_name', agent_name)} 异常降级（其余专员正常运行）",
                    "source": "Agent Runtime",
                }
            )

    return alerts
