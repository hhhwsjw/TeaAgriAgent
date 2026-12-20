"""
第 3 层 · MCP 工具服务 2：MySQL 实时库存核验与满减券确定性算价服务（端口 :8003）
核心工程设计：
  - 绝不让大模型口算订单金额、多件折扣与满减券；
  - 所有商品单价、直播价、实时库存与最优满减券全部从 MySQL 8（UnifiedDB）实时查询并确定性精确计算；
  - 购买数量超过实时库存时，直接返回 [STOCK_SHORTAGE] 防超卖硬拦截！
"""

import os
import sys
from typing import Any, Dict, List, Optional

import uvicorn
from python_a2a import FastMCP, create_fastapi_app

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger
from data.init_commerce_db import init_commerce_db

conf = Config()
logger = get_logger("MCPPricing")

# 启动时自动初始化并同步商品/优惠券/红线种子数据至 MySQL 8（未启动时自动降级本地库）
db = init_commerce_db()


def _find_product(keyword: str) -> Optional[Dict[str, Any]]:
    kw = keyword.strip()
    if not kw:
        return None
    like = f"%{kw}%"
    row = db.fetchone(
        """
        SELECT * FROM products
        WHERE sku_code = %s OR name LIKE %s OR aliases LIKE %s OR category LIKE %s
        LIMIT 1
        """,
        (kw.upper(), like, like, like),
    )
    return row


def _list_coupons(channel: str = "all") -> List[Dict[str, Any]]:
    if channel == "live":
        return db.fetchall("SELECT * FROM coupons ORDER BY discount_amount DESC")
    return db.fetchall("SELECT * FROM coupons WHERE channel = 'all' ORDER BY discount_amount DESC")


def _parse_kv(raw: str) -> Dict[str, str]:
    return {p.split("=", 1)[0].strip(): p.split("=", 1)[1].strip() for p in raw.split("&") if "=" in p}


def create_server():
    mcp = FastMCP(name="TeaPricingInventoryTools")

    @mcp.tool(
        name="query_sku_stock_and_price",
        description=(
            "查询指定茶叶商品（或 SKU 编号）的实时库存、日常价、直播间专属价与小黄车链接号。"
            "调用时必须只传一个字符串参数，格式严格为：product=商品名或SKU，"
            "例如 product=老白茶 或 product=FD-LBC-300"
        ),
    )
    def query_sku_stock_and_price(product: str = "", input: str = "") -> str:
        raw = product or input
        if "product=" in raw:
            raw = _parse_kv(raw).get("product", raw)
        kw = raw.strip()
        logger.info(f"查询商品实时库存与价格 [db={db.backend}]: product={kw}")

        if not kw or kw.lower() in ("all", "全部", "列表"):
            rows = db.fetchall("SELECT * FROM products ORDER BY id ASC")
            lines = [f"【本店实时在售茶叶清单 · 数据源:{db.backend}】"]
            for r in rows:
                lines.append(
                    f"- {r['link_no']} | {r['name']}（SKU:{r['sku_code']}，{r['spec']}）"
                    f"｜日常价 ¥{float(r['unit_price']):.2f}｜直播价 ¥{float(r['live_price']):.2f}｜库存 {r['stock']} 盒"
                )
            return "\n".join(lines)

        row = _find_product(kw)
        if not row:
            return f"暂未在商品库中查到“{kw}”。本店在售核心品类包括：清香/浓香铁观音、福鼎五年老白茶、白牡丹、武夷正岩肉桂、大红袍、金骏眉、福州九窨茉莉花茶。"

        return (
            f"【实时库存与价格核验 · {row['name']} | 数据源:{db.backend}】\n"
            f"- SKU 编号：{row['sku_code']}（{row['link_no']}，{row['spec']}）\n"
            f"- 产地与品类：{row['origin']} · {row['category']}\n"
            f"- 日常标价：¥{float(row['unit_price']):.2f} / 盒\n"
            f"- 直播间专享价：¥{float(row['live_price']):.2f} / 盒\n"
            f"- 当前可售实时库存：{row['stock']} 盒（{'现货充足，48小时内顺丰发货' if int(row['stock']) >= 10 else '库存紧张，建议尽快拍下'}）"
        )

    @mcp.tool(
        name="calculate_order_quote",
        description=(
            "确定性精确计算某款茶叶购买指定盒数的折后价、最优满减优惠券及最终到手价，并校验实时库存防超卖。"
            "调用时必须只传一个字符串参数，格式严格为：product=商品名或SKU&qty=数量&channel=guide或live，"
            "例如 product=老白茶&qty=2&channel=live"
        ),
    )
    def calculate_order_quote(
        product: str = "",
        qty: str = "1",
        channel: str = "live",
        input: str = "",
    ) -> str:
        if (not product) and input:
            kv = _parse_kv(input)
            product = kv.get("product", input).strip()
            qty = kv.get("qty", qty).strip()
            channel = kv.get("channel", channel).strip() or "live"

        product = product.strip()
        try:
            quantity = max(1, int(float(qty)))
        except Exception:
            quantity = 1
        channel = "live" if "live" in channel.lower() or "直播" in channel else "guide"

        logger.info(f"执行确定性算价 [db={db.backend}]: product={product}, qty={quantity}, channel={channel}")

        row = _find_product(product)
        if not row:
            return f"未找到商品“{product}”，无法精确算价。请提供具体茶名（如安溪铁观音、福鼎老白茶、武夷肉桂、金骏眉、大红袍、白牡丹、茉莉花茶）。"

        stock = int(row["stock"])
        if quantity > stock:
            return (
                f"[STOCK_SHORTAGE] 库存不足拦截！「{row['name']}」（SKU:{row['sku_code']}）当前实时库存仅剩 {stock} 盒，"
                f"无法满足您 {quantity} 盒的下单需求。建议调整购买数量至 {stock} 盒以内，或搭配同价位现货礼盒凑单。"
            )

        base_price = float(row["live_price"]) if channel == "live" else float(row["unit_price"])
        subtotal = round(base_price * quantity, 2)

        # 多盒阶梯优惠：满 2 盒享 95 折
        bundle_discount = round(subtotal * 0.05, 2) if quantity >= 2 else 0.0
        after_bundle = round(subtotal - bundle_discount, 2)

        # 自动匹配最优可用满减券
        coupons = _list_coupons(channel=channel)
        best_coupon = None
        for c in coupons:
            if after_bundle >= float(c["min_spend"]):
                best_coupon = c
                break

        coupon_discount = float(best_coupon["discount_amount"]) if best_coupon else 0.0
        final_pay = round(max(0.0, after_bundle - coupon_discount), 2)
        avg_per_box = round(final_pay / quantity, 2)
        total_saved = round(float(row["unit_price"]) * quantity - final_pay, 2)

        coupon_line = (
            f"{best_coupon['title']}（立减 ¥{coupon_discount:.2f}）"
            if best_coupon
            else "暂未达满减门槛（满99减15 / 满200减30 / 满500减90）"
        )
        return (
            f"【确定性订单算价单 · {row['name']} | 数据源:{db.backend}】\n"
            f"- 商品规格：{row['sku_code']}（{row['link_no']}，{row['spec']}）× {quantity} 盒（实时库存 {stock} 盒，库存校验通过）\n"
            f"- 计价渠道：{'直播间专享价' if channel == 'live' else '店铺日常价'} ¥{base_price:.2f} × {quantity} = ¥{subtotal:.2f}\n"
            f"- 多盒阶梯优惠：{'满2盒95折，立减 ¥' + f'{bundle_discount:.2f}' if bundle_discount > 0 else '单盒无多件折'}\n"
            f"- 自动匹配最优券：{coupon_line}\n"
            f"- **最终实付到手价：¥{final_pay:.2f}**（折合单盒 ¥{avg_per_box:.2f}，比日常价共省 ¥{total_saved:.2f}）"
        )

    app = create_fastapi_app(mcp)
    logger.info(f"实时库存与算价 MCP 服务启动 -> http://127.0.0.1:{conf.mcp_pricing_port}")
    uvicorn.run(app, host="127.0.0.1", port=conf.mcp_pricing_port)


if __name__ == "__main__":
    create_server()
