"""
SQLite 国家茶园用药合规与安全间隔期数据库初始化脚本
零外部数据库安装依赖，启动时自动创建 data/tea_pesticides.db 并写入国家茶园农药合规白名单与禁用红线表。
"""

import os
import sqlite3
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config


SEED_PESTICIDES = [
    # (name, aliases, category, status, phi_days, target_pests, max_dosage, note)
    ("联苯菊酯", "天王星,bifenthrin", "拟除虫菊酯类", "ALLOWED", 7, "茶小绿叶蝉,茶尺蠖,茶橙瘿螨,红蜘蛛,黑刺粉虱", "2.5%乳油 1500~2000倍液", "低毒高效，但安全间隔期为 7 天，春茶临采前不足 7 天严禁使用。"),
    ("吡虫啉", "一遍净,imidacloprid", "新烟碱类", "ALLOWED", 7, "茶小绿叶蝉,茶蚜,黑刺粉虱", "10%可湿性粉剂 2000~3000倍液", "内吸性杀虫剂，严禁在茶树花期施用，防止危害蜜蜂。"),
    ("茚虫威", "安打,indoxacarb", "噁二嗪类", "ALLOWED", 7, "茶尺蠖,茶毛虫,茶小绿叶蝉", "15%悬浮剂 2500~3000倍液", "对鳞翅目食叶害虫特效，需注意轮换用药。"),
    ("苦参碱", "植物源苦参碱,matrine", "生物农药", "ALLOWED", 3, "茶小绿叶蝉,茶毛虫,红蜘蛛,茶橙瘿螨,黑刺粉虱", "0.3%水剂 800~1000倍液", "绿色食品茶园推荐生物农药，安全间隔期仅 3 天，适合临近采茶期应急使用。"),
    ("藜芦碱", "绿保素,veratrine", "生物农药", "ALLOWED", 3, "红蜘蛛,茶橙瘿螨,茶蚜,茶小绿叶蝉", "0.5%可溶液剂 800~1000倍液", "植物源广谱杀螨杀虫剂，低残留，安全间隔期 3 天。"),
    ("苏云金杆菌", "Bt,BT制剂,苏云金芽孢杆菌", "微生物农药", "ALLOWED", 0, "茶尺蠖,茶毛虫,食叶害虫", "8000IU/微升悬浮剂 500~800倍液", "纯生物制剂，安全间隔期 0 天，对人畜与天敌极安全，低龄幼虫期效果最佳。"),
    ("吡唑醚菌酯", "凯润,pyraclostrobin", "甲氧基丙烯酸酯类杀菌剂", "ALLOWED", 10, "茶炭疽病,茶饼病,茶云纹叶枯病", "25%悬浮剂 1500~2000倍液", "广谱高效杀菌剂，安全间隔期较长（10 天），务必提前规划采摘窗口。"),
    ("嘧菌酯", "阿米西达,azoxystrobin", "甲氧基丙烯酸酯类杀菌剂", "ALLOWED", 7, "茶云纹叶枯病,茶炭疽病,茶饼病", "25%悬浮剂 1500倍液", "病害初发期预防效果佳，安全间隔期 7 天。"),
    ("矿物油", "机油乳剂,绿颖", "矿物源农药", "ALLOWED", 3, "红蜘蛛,茶橙瘿螨,介壳虫,黑刺粉虱", "99%乳油 200~300倍液", "物理窒息杀螨，不易产生抗性，高温 >= 32℃ 禁止喷施防药害。"),
    # ==================== 国家茶园明令禁用/红线农药 ====================
    ("氰戊菊酯", "速灭杀丁,fenvalerate", "拟除虫菊酯类", "BANNED", 999, "茶小绿叶蝉,茶尺蠖", "严禁使用", "【国家明令茶园禁用】易导致茶叶农残超标及欧盟出口退运，请改用联苯菊酯或苦参碱！"),
    ("三氯杀螨醇", "开乐散,dicofol", "有机氯杀螨剂", "BANNED", 999, "红蜘蛛,茶橙瘿螨", "严禁使用", "【国家明令禁止生产销售使用】持久性有机污染物，请改用藜芦碱、苦参碱或矿物油！"),
    ("乐果", "氧化乐果,dimethoate", "有机磷高毒农药", "BANNED", 999, "茶蚜,茶小绿叶蝉", "严禁使用", "【农业农村部规定茶树严禁使用】高毒高残留风险，请改用吡虫啉或苦参碱！"),
    ("水胺硫磷", "isocarbophos", "有机磷剧毒农药", "BANNED", 999, "红蜘蛛,茶尺蠖", "严禁使用", "【国家茶园严格禁用剧毒农药】触碰食品安全红线，严禁在茶园出现！"),
    ("克百威", "呋喃丹,carbofuran", "氨基甲酸酯剧毒农药", "BANNED", 999, "地下害虫", "严禁使用", "【国家高毒禁限用农药】茶树全周期绝对禁止使用！"),
    ("草甘膦", "农达,glyphosate", "化学除草剂", "BANNED", 999, "茶园杂草", "绿色茶园禁用", "【福建生态茶园/绿色食品茶园严禁使用化学除草剂】易造成茶叶水溶性残留与土壤退化，请改用人工割草或覆草控草！"),
]


def init_pesticide_db(db_path: str | None = None) -> str:
    conf = Config()
    target_path = db_path or conf.pesticide_db
    os.makedirs(os.path.dirname(target_path), exist_ok=True)

    conn = sqlite3.connect(target_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS pesticides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            aliases TEXT NOT NULL,
            category TEXT NOT NULL,
            status TEXT NOT NULL,
            phi_days INTEGER NOT NULL,
            target_pests TEXT NOT NULL,
            max_dosage TEXT NOT NULL,
            note TEXT NOT NULL
        )
        """
    )

    for row in SEED_PESTICIDES:
        cur.execute(
            """
            INSERT INTO pesticides (name, aliases, category, status, phi_days, target_pests, max_dosage, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                aliases=excluded.aliases,
                category=excluded.category,
                status=excluded.status,
                phi_days=excluded.phi_days,
                target_pests=excluded.target_pests,
                max_dosage=excluded.max_dosage,
                note=excluded.note
            """,
            row,
        )

    conn.commit()
    conn.close()
    return target_path


if __name__ == "__main__":
    path = init_pesticide_db()
    print(f"已初始化 SQLite 国家茶园用药合规库: {path} (共 {len(SEED_PESTICIDES)} 条记录)")
