"""
第 3 层 · MCP 工具服务 3：国家茶园用药合规核验与安全间隔期(PHI)确定性计算服务（端口 :8004）
核心工程亮点：
  1. 不让大模型凭记忆瞎猜农药合不合规、不让大模型口算安全采摘日期；
  2. 直接查 SQLite 国家茶园农药合规库，遇到禁限用农药硬拦截（REDLINE_BLOCKED），
     并按 spray_date + phi_days 精确推算最早可采摘日期，比对计划采茶日触发 PHI_VIOLATION 预警！
"""

import os
import sqlite3
import sys
from datetime import datetime, timedelta
import pytz
import uvicorn
from python_a2a import FastMCP, create_fastapi_app

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger
from data.init_db import init_pesticide_db

conf = Config()
logger = get_logger("MCPCompliance")

# 启动时自动确保 SQLite 农药合规库存在
init_pesticide_db(conf.pesticide_db)


def _query_pesticide_row(name: str):
    conn = sqlite3.connect(conf.pesticide_db)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM pesticides WHERE name LIKE ? OR aliases LIKE ? LIMIT 1",
        (f"%{name}%", f"%{name}%"),
    )
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def _recommend_alternatives(pest_hint: str, max_phi: int = 3):
    conn = sqlite3.connect(conf.pesticide_db)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    if pest_hint:
        cur.execute(
            "SELECT name, phi_days, category, max_dosage FROM pesticides "
            "WHERE status='ALLOWED' AND phi_days <= ? AND target_pests LIKE ? ORDER BY phi_days ASC",
            (max_phi, f"%{pest_hint}%"),
        )
    else:
        cur.execute(
            "SELECT name, phi_days, category, max_dosage FROM pesticides "
            "WHERE status='ALLOWED' AND phi_days <= ? ORDER BY phi_days ASC LIMIT 3",
            (max_phi,),
        )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def create_server():
    mcp = FastMCP(name="TeaComplianceTools")

    @mcp.tool(
        name="check_pesticide_compliance",
        description=(
            "核验某农药在茶园是否合规、是否触碰禁用红线，并精确计算安全间隔期(PHI)与最早采茶日期。"
            "调用时必须只传一个字符串参数，格式严格为："
            "pesticide=农药名&spray_date=YYYY-MM-DD&harvest_date=YYYY-MM-DD（harvest_date 可选），"
            "例如 pesticide=联苯菊酯&spray_date=2026-12-14&harvest_date=2026-12-19"
        ),
    )
    def check_pesticide_compliance(
        pesticide: str = "",
        spray_date: str = "",
        harvest_date: str = "",
        input: str = "",
    ) -> str:
        if not pesticide and input:
            parts = dict(p.split("=", 1) for p in input.split("&") if "=" in p)
            pesticide = parts.get("pesticide", input).strip()
            spray_date = spray_date or parts.get("spray_date", "").strip()
            harvest_date = harvest_date or parts.get("harvest_date", "").strip()

        pesticide = pesticide.strip()
        logger.info(
            f"执行用药合规核验: pesticide={pesticide}, spray_date={spray_date}, harvest_date={harvest_date}"
        )

        row = _query_pesticide_row(pesticide)
        if not row:
            return (
                f"【未收录提醒】国家茶园常用合规库暂未检索到“{pesticide}”。"
                f"为防范农残风险，请勿擅自施用未登记药剂，建议优先选用苦参碱、藜芦碱或苏云金杆菌等茶园登记生物农药。"
            )

        # 红线 1：国家茶园明令禁用农药 -> 硬拦截！
        if row["status"] == "BANNED":
            alts = _recommend_alternatives("", max_phi=7)
            alt_text = "、".join(f"{a['name']}(安全间隔期{a['phi_days']}天)" for a in alts[:3])
            return (
                f"[REDLINE_BLOCKED] 严禁使用「{row['name']}」（类别：{row['category']}）！\n"
                f"- 禁用依据：{row['note']}\n"
                f"- 绿色合规替代建议：{alt_text}"
            )

        # 允许用药 -> 精确计算安全采摘日期
        today_str = datetime.now(pytz.timezone(conf.timezone)).strftime("%Y-%m-%d")
        base_date_str = spray_date or today_str
        try:
            spray_dt = datetime.strptime(base_date_str, "%Y-%m-%d")
        except ValueError:
            spray_dt = datetime.strptime(today_str, "%Y-%m-%d")
            base_date_str = today_str

        phi = int(row["phi_days"])
        earliest_dt = spray_dt + timedelta(days=phi)
        earliest_str = earliest_dt.strftime("%Y-%m-%d")

        phi_check_line = f"- 安全采摘窗：若 {base_date_str} 施药，最早安全采摘日期为 **{earliest_str}**（安全间隔期 {phi} 天）。"
        if harvest_date:
            try:
                harvest_dt = datetime.strptime(harvest_date, "%Y-%m-%d")
                gap_days = (harvest_dt - spray_dt).days
                if harvest_dt < earliest_dt:
                    short_days = (earliest_dt - harvest_dt).days
                    short_alts = _recommend_alternatives("", max_phi=max(0, gap_days))
                    alt_str = (
                        "、".join(f"{a['name']}(安全间隔期{a['phi_days']}天)" for a in short_alts)
                        if short_alts
                        else "改用人工/黄板/防虫网物理防控，避免化学施药"
                    )
                    phi_check_line = (
                        f"[PHI_VIOLATION] ⚠️ 采摘间隔不足，严禁现在施用「{row['name']}」！\n"
                        f"- 计划采摘日 {harvest_date} 距施药日仅 {gap_days} 天，低于法定安全间隔期 {phi} 天（还差 {short_days} 天，最早须 {earliest_str} 后采摘）。\n"
                        f"- 紧急合规替代方案：{alt_str}"
                    )
                else:
                    phi_check_line = (
                        f"✅ 安全间隔期校验通过：计划采摘日 {harvest_date} 距施药日 {gap_days} 天 >= 法定 {phi} 天（最早 {earliest_str} 即可采摘）。"
                    )
            except ValueError:
                pass

        return (
            f"【合规核验结果 · {row['name']}】\n"
            f"- 合规状态：允许使用（{row['category']}）\n"
            f"- 适用对象：{row['target_pests']}\n"
            f"- 推荐剂量：{row['max_dosage']}\n"
            f"{phi_check_line}\n"
            f"- 注意事项：{row['note']}"
        )

    @mcp.tool(
        name="recommend_safe_pesticides",
        description=(
            "按病虫害名称及最大可接受安全间隔期(天)推荐国家茶园合规用药。"
            "调用时必须只传一个字符串参数，格式严格为：pest=病虫害名&max_phi=天数，"
            "例如 pest=红蜘蛛&max_phi=5"
        ),
    )
    def recommend_safe_pesticides(pest: str = "", max_phi: str = "10", input: str = "") -> str:
        if not pest and input:
            parts = dict(p.split("=", 1) for p in input.split("&") if "=" in p)
            pest = parts.get("pest", input).strip()
            max_phi = parts.get("max_phi", max_phi).strip()
        try:
            phi_limit = int(max_phi)
        except ValueError:
            phi_limit = 10

        rows = _recommend_alternatives(pest, max_phi=phi_limit)
        if not rows:
            return f"未找到针对“{pest}”且安全间隔期 <= {phi_limit} 天的登记药剂，建议采用物理防控（黄板/修剪/勤采）或延后采摘。"
        lines = [f"针对「{pest}」（要求安全间隔期 <= {phi_limit} 天）的合规推荐药剂："]
        for r in rows:
            lines.append(f"- {r['name']}（{r['category']}，安全间隔期 {r['phi_days']} 天，参考剂量：{r['max_dosage']}）")
        return "\n".join(lines)

    app = create_fastapi_app(mcp)
    logger.info(f"用药合规 MCP 服务启动 -> http://127.0.0.1:{conf.mcp_compliance_port}")
    uvicorn.run(app, host="127.0.0.1", port=conf.mcp_compliance_port)


if __name__ == "__main__":
    create_server()
