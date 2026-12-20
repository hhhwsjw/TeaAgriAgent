"""
电商商品库存、满减优惠券与《广告法》直播合规红线数据库初始化脚本
基于 storage.db.UnifiedDB（优先写入 MySQL 8.x，未启动时自动降级本地库），支持幂等重复执行。
"""

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from storage.db import UnifiedDB

SEED_PRODUCTS = [
    ("AX-TGY-250", "安溪感德清香型铁观音礼盒", "铁观音,清香铁观音,清香型铁观音,安溪铁观音", "福建安溪", "乌龙茶", "250g双罐礼盒", 298.0, 268.0, 86, 1, "1号链接"),
    ("AX-TGY-NONG-250", "安溪传统炭焙浓香型铁观音", "浓香铁观音,浓香型铁观音,炭焙铁观音", "福建安溪", "乌龙茶", "250g罐装礼盒", 258.0, 228.0, 54, 1, "2号链接"),
    ("FD-LBC-300", "福鼎2019年五年陈寿眉老白茶饼礼盒", "老白茶,寿眉,老白茶饼,福鼎老白茶,五年老白茶", "福建福鼎", "白茶", "300g茶饼礼盒", 368.0, 328.0, 42, 1, "3号链接"),
    ("FD-BM-150", "福鼎明前特级白牡丹散茶礼盒", "白牡丹,福鼎白牡丹,明前白茶", "福建福鼎", "白茶", "150g礼盒装", 288.0, 258.0, 35, 1, "4号链接"),
    ("WYS-RG-160", "武夷山正岩中足火肉桂礼盒", "肉桂,正岩肉桂,武夷肉桂,岩茶肉桂", "福建武夷山", "武夷岩茶", "160g(20泡礼盒)", 520.0, 468.0, 18, 1, "5号链接"),
    ("WYS-DHP-200", "武夷山醇香大红袍口粮罐装", "大红袍,武夷大红袍,大红袍口粮", "福建武夷山", "武夷岩茶", "200g铁罐装", 158.0, 138.0, 120, 0, "6号链接"),
    ("WYS-JJM-120", "武夷山桐木关风味金骏眉小罐礼盒", "金骏眉,红茶,金骏眉红茶,小罐红茶", "福建武夷山", "红茶", "120g(24小罐礼盒)", 358.0, 318.0, 29, 1, "7号链接"),
    ("FZ-MLH-150", "福州非遗九窨茉莉花茶罐装", "茉莉花茶,福州茉莉花茶,九窨茉莉", "福建福州", "花茶", "150g礼罐装", 168.0, 148.0, 95, 0, "8号链接"),
]

SEED_COUPONS = [
    ("LIVE_NEW_15", "直播间新人立减券", 99.0, 15.0, "live", "满99元减15元，直播间专属"),
    ("FULL_200_30", "店铺满200减30券", 200.0, 30.0, "all", "全店通用，满200元减30元"),
    ("FULL_500_90", "礼盒大额满500减90券", 500.0, 90.0, "all", "满500元减90元，适合多盒送礼"),
    ("FULL_800_160", "团购满800减160券", 800.0, 160.0, "all", "企业团购/多件礼盒适用"),
]

SEED_AD_REDLINES = [
    ("抗癌", "医疗功效宣称", "REDLINE", "《广告法》第17条：普通食品/茶叶禁止涉及疾病治疗及防癌抗癌功能", "改为描述茶多酚天然成分与清爽口感体验"),
    ("防癌", "医疗功效宣称", "REDLINE", "《广告法》第17条：禁止普通食品宣称防癌功效", "改为“富含天然茶多酚，日常清饮解腻”"),
    ("降三高", "医疗功效宣称", "REDLINE", "《广告法》第17条：严禁普通茶叶宣称降血压/降血脂/降血糖", "改为“餐后喝一杯清爽解腻、体感轻盈”"),
    ("降血压", "医疗功效宣称", "REDLINE", "《广告法》第17条：严禁非药品宣传降血压疗效", "改为“日常品茗放松心情，茶汤温和顺口”"),
    ("降血糖", "医疗功效宣称", "REDLINE", "《广告法》第17条：严禁非药品宣传降血糖疗效", "改为“零糖零添加纯茶原叶，日常解渴优选”"),
    ("降血脂", "医疗功效宣称", "REDLINE", "《广告法》第17条：严禁非药品宣传降血脂疗效", "改为“饭后饮用口感清爽不油腻”"),
    ("治胃病", "医疗功效宣称", "REDLINE", "《广告法》第17条：普通茶饮严禁宣称治疗胃病或药用功效", "改为“全发酵/陈化老茶，茶性温和、入口顺滑不刺激”"),
    ("根治", "医疗功效宣称", "REDLINE", "《广告法》第17条：普通食品严禁使用医疗用语“根治”", "删除医疗表述，聚焦产地、年份、香气与耐泡度"),
    ("包治", "医疗功效宣称", "REDLINE", "《广告法》第17条：严禁虚假夸大医疗功效", "删除疗效表述，仅介绍风味与适用场景"),
    ("治百病", "医疗功效宣称", "REDLINE", "《广告法》第17条：严重触碰食品广告医疗宣称红线，直播间极易被封号", "改为“老白茶年份足、枣香绵甜，秋冬煮茶很舒服”"),
    ("减肥神茶", "医疗/虚假功效", "REDLINE", "《广告法》第28条：禁止暗示普通茶叶具备减肥医疗/保健功效", "改为“0糖0卡纯原叶茶，佐餐解腻”"),
    ("全网第一", "极限绝对化用语", "REDLINE", "《广告法》第9条：禁止使用“国家级、最高级、最佳、全网第一”等绝对化用语", "改为“本店复购口碑款 / 直播间热销推荐款”"),
    ("销量第一", "极限绝对化用语", "REDLINE", "《广告法》第9条：无权威第三方数据背书严禁宣称销量第一", "改为“店铺人气热卖款”"),
    ("国家级", "极限绝对化用语", "REDLINE", "《广告法》第9条：禁止滥用“国家级”作为商业宣传词", "改为“福建核心产区非遗工艺传承制作”"),
    ("最顶级", "极限绝对化用语", "REDLINE", "《广告法》第9条：禁止使用“最/顶级/极品”等绝对化极限词", "改为“核心产区甄选高阶品鉴款”"),
    ("极品", "极限绝对化用语", "REDLINE", "《广告法》第9条及平台直播规范：易触发极限词违规判定", "改为“头采甄选礼盒款 / 高品质核心产区茶”"),
    ("绝对最好", "极限绝对化用语", "REDLINE", "《广告法》第9条：严禁使用“绝对/最好”等极限词", "改为“备受茶友喜爱的诚意口碑款”"),
    ("零副作用", "医疗类诱导用语", "REDLINE", "《广告法》第17条：禁止套用药品术语宣传普通食品", "改为“纯原叶无香精无添加，安心日常品饮”"),
]


def init_commerce_db(db: UnifiedDB | None = None) -> UnifiedDB:
    store = db or UnifiedDB()
    is_mysql = store.backend == "mysql"

    for row in SEED_PRODUCTS:
        if is_mysql:
            store.execute(
                """
                INSERT INTO products (sku_code, name, aliases, origin, category, spec, unit_price, live_price, stock, gift_box, link_no)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    name=VALUES(name), aliases=VALUES(aliases), origin=VALUES(origin),
                    category=VALUES(category), spec=VALUES(spec), unit_price=VALUES(unit_price),
                    live_price=VALUES(live_price), stock=VALUES(stock), gift_box=VALUES(gift_box), link_no=VALUES(link_no)
                """,
                row,
            )
        else:
            store.execute(
                """
                INSERT INTO products (sku_code, name, aliases, origin, category, spec, unit_price, live_price, stock, gift_box, link_no)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(sku_code) DO UPDATE SET
                    name=excluded.name, aliases=excluded.aliases, origin=excluded.origin,
                    category=excluded.category, spec=excluded.spec, unit_price=excluded.unit_price,
                    live_price=excluded.live_price, stock=excluded.stock, gift_box=excluded.gift_box, link_no=excluded.link_no
                """,
                row,
            )

    for row in SEED_COUPONS:
        if is_mysql:
            store.execute(
                """
                INSERT INTO coupons (coupon_code, title, min_spend, discount_amount, channel, note)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    title=VALUES(title), min_spend=VALUES(min_spend),
                    discount_amount=VALUES(discount_amount), channel=VALUES(channel), note=VALUES(note)
                """,
                row,
            )
        else:
            store.execute(
                """
                INSERT INTO coupons (coupon_code, title, min_spend, discount_amount, channel, note)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT(coupon_code) DO UPDATE SET
                    title=excluded.title, min_spend=excluded.min_spend,
                    discount_amount=excluded.discount_amount, channel=excluded.channel, note=excluded.note
                """,
                row,
            )

    for row in SEED_AD_REDLINES:
        if is_mysql:
            store.execute(
                """
                INSERT INTO ad_redlines (keyword, category, severity, law_basis, safe_rewrite)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    category=VALUES(category), severity=VALUES(severity),
                    law_basis=VALUES(law_basis), safe_rewrite=VALUES(safe_rewrite)
                """,
                row,
            )
        else:
            store.execute(
                """
                INSERT INTO ad_redlines (keyword, category, severity, law_basis, safe_rewrite)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT(keyword) DO UPDATE SET
                    category=excluded.category, severity=excluded.severity,
                    law_basis=excluded.law_basis, safe_rewrite=excluded.safe_rewrite
                """,
                row,
            )
    return store


if __name__ == "__main__":
    s = init_commerce_db()
    print(f"已初始化电商与广告法合规库 [backend={s.backend}] (商品 {len(SEED_PRODUCTS)} / 优惠券 {len(SEED_COUPONS)} / 红线 {len(SEED_AD_REDLINES)})")
