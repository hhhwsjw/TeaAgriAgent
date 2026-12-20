"""
第 3 层 · MCP 工具服务 3：《广告法》直播违禁词硬拦截与合规话术卡片生成服务（端口 :8004）
核心工程设计：
  1. 从 MySQL 8（UnifiedDB）读取国家《广告法》医疗功效宣称与极限绝对化用语红线表；
  2. 命中任一红线词立刻返回 [AD_REDLINE_BLOCKED] 精确状态码 + 法规依据 + 合规替代话术；
  3. 未命中任何违禁词时严禁输出状态码字样，保证下游护栏 0% 误报率；
  4. 支持结合商品表实时数据生成 4 段式高转化合规直播间提词卡。
"""

import os
import sys
from typing import Any, Dict, List

import uvicorn
from python_a2a import FastMCP, create_fastapi_app

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger
from data.init_commerce_db import init_commerce_db

conf = Config()
logger = get_logger("MCPAdCompliance")
db = init_commerce_db()


def _scan_redlines(text: str) -> List[Dict[str, Any]]:
    rows = db.fetchall("SELECT * FROM ad_redlines")
    hits = []
    lower_text = text.lower()
    for r in rows:
        if r["keyword"].lower() in lower_text:
            hits.append(r)
    return hits


def create_server():
    mcp = FastMCP(name="TeaLiveComplianceTools")

    @mcp.tool(
        name="check_ad_compliance",
        description=(
            "依据《中华人民共和国广告法》与直播平台合规规范，确定性检测待播报话术或用户诱导文案是否触碰医疗功效/极限词红线。"
            "调用时必须只传一个字符串参数，格式严格为：text=待检测话术或用户提问，"
            "例如 text=能不能在直播间说老白茶能降三高治百病"
        ),
    )
    def check_ad_compliance(text: str = "", input: str = "") -> str:
        raw = text or input
        if "text=" in raw:
            raw = raw.split("text=", 1)[1].split("&")[0].strip()
        logger.info(f"执行广告法红线扫描 [db={db.backend}]: text={raw[:80]}")

        hits = _scan_redlines(raw)
        if hits:
            lines = [
                f"[AD_REDLINE_BLOCKED] 检测到 {len(hits)} 处严重触碰《广告法》与直播封号红线的违规词，已硬拦截！"
            ]
            for h in hits:
                lines.append(
                    f"- 命中红线词：「{h['keyword']}」（类别：{h['category']}）\n"
                    f"  法规依据：{h['law_basis']}\n"
                    f"  合规改写建议：{h['safe_rewrite']}"
                )
            lines.append("【强制指令】严禁在直播或导购回复中附和上述违规功效或极限词，请立刻按合规改写建议输出真实口感、产地工艺与价格福利！")
            return "\n".join(lines)

        return (
            "【广告法合规校验通过】未检测到医疗功效宣称或绝对化极限词，可安全用于导购回复与直播间口播。"
            "（温馨提示：口播时请继续聚焦福建核心产区、制茶工艺、香气口感与真实优惠价。）"
        )

    @mcp.tool(
        name="generate_live_script_card",
        description=(
            "基于商品库实时数据生成 4 段式合规高转化直播间带货提词卡（痛点破冰->产地工艺->口感描述->库存福利）。"
            "调用时必须只传一个字符串参数，格式严格为：product=商品名或SKU&angle=卖点侧重(可选)，"
            "例如 product=老白茶&angle=送长辈温和不伤胃"
        ),
    )
    def generate_live_script_card(product: str = "", angle: str = "", input: str = "") -> str:
        if not product and input:
            parts = dict(p.split("=", 1) for p in input.split("&") if "=" in p)
            product = parts.get("product", input).strip()
            angle = angle or parts.get("angle", "").strip()

        like = f"%{product.strip()}%"
        row = db.fetchone(
            "SELECT * FROM products WHERE sku_code = %s OR name LIKE %s OR aliases LIKE %s LIMIT 1",
            (product.strip().upper(), like, like),
        )
        if not row:
            return (
                f"未找到商品“{product}”的直播建品信息。建议改选店内现货爆款："
                "1号链接清香铁观音、3号链接福鼎五年老白茶、5号链接武夷正岩肉桂、7号链接金骏眉。"
            )

        # 同时对 angle 卖点做一次红线扫描，防止带病生成话术
        angle_hits = _scan_redlines(angle) if angle else []
        prefix = ""
        if angle_hits:
            kws = "、".join(h["keyword"] for h in angle_hits)
            prefix = (
                f"[AD_REDLINE_BLOCKED] 卖点提示中包含违规词「{kws}」，已自动剔除并替换为合规卖点！\n"
            )
            angle = "产地正宗、口感醇厚、茶性温和顺口"

        return (
            f"{prefix}"
            f"【🎙️ 直播间合规提词卡 · {row['name']} ({row['link_no']})】\n"
            f"- ① 痛点破冰：家里买茶怕踩坑、送礼怕不够体面？今天直接把{row['origin']}源头好茶搬进直播间！\n"
            f"- ② 产地与卖点：{row['origin']}核心产区，{row['spec']}，主打「{angle or '原叶真材实料、香气纯正耐泡'}」，无香精无添加。\n"
            f"- ③ 价格与稀缺逼单：日常标价 ¥{float(row['unit_price']):.2f}，今天直播间专属价只要 **¥{float(row['live_price']):.2f}**，"
            f"拍 2 盒叠加 95 折和满减券更划算！后台实时库存仅剩 **{row['stock']} 盒**。\n"
            f"- ④ 行动号召：想要的宝宝直接点下方 **{row['link_no']}**，先领券再拍，48 小时顺丰发货！"
        )

    app = create_fastapi_app(mcp)
    logger.info(f"直播广告法合规 MCP 服务启动 -> http://127.0.0.1:{conf.mcp_ad_compliance_port}")
    uvicorn.run(app, host="127.0.0.1", port=conf.mcp_ad_compliance_port)


if __name__ == "__main__":
    create_server()
