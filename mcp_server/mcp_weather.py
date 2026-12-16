"""
第 3 层 · MCP 工具服务 1：农事气象与喷药窗口判定服务（端口 :8002）
能力：
  1. 调用和风天气实时 API 查询福建主要茶区及全国城市的天气预报（支持兜底防断网）；
  2. 内置确定性【农业喷药气象规则引擎】：自动校验降雨、大风、高温三大风险，输出明确作业建议。
"""

import os
import re
import sys
import requests
import uvicorn
from python_a2a import FastMCP, create_fastapi_app

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger

conf = Config()
logger = get_logger("MCPWeather")


def evaluate_spraying_window(day: dict) -> str:
    """农业施药气象规则引擎：根据降水、风力、最高温判定当天是否适合田间喷药。"""
    text_day = str(day.get("textDay", ""))
    precip = float(day.get("precip", 0) or 0)
    temp_max = float(day.get("tempMax", 20) or 20)
    wind_str = str(day.get("windScaleDay", "1-3"))
    wind_nums = [int(n) for n in re.findall(r"\d+", wind_str)]
    max_wind = max(wind_nums) if wind_nums else 2

    warnings = []
    if "雨" in text_day or precip >= 0.5:
        warnings.append(f"❌ 不宜喷药：有降雨风险（{text_day}，预计降水量 {precip}mm），药液易被冲刷失效并造成水体污染，请避开降雨日。")
    if max_wind >= 4:
        warnings.append(f"⚠️ 风力偏大风险（{wind_str}级）：雾滴易漂移影响药效及周边地块，建议等待风力 <= 3 级的清晨或傍晚作业。")
    if temp_max >= 32:
        warnings.append(f"⚠️ 高温药害风险（最高 {temp_max}℃）：强光高温下喷药易灼伤嫩芽，建议 16:30 后施药。")

    if not warnings:
        return "✅ 适宜田间喷药：无明显降雨且温风条件平稳，建议在清晨 6:00-9:00 或傍晚 16:00-18:30 作业。"
    return "；".join(warnings)


def fetch_agri_weather(city: str, date: str) -> str:
    """获取和风天气真实数据并附加农事喷药窗口判定；网络异常时降级至本地福建茶区兜底数据。"""
    headers = {"X-QW-Api-Key": conf.weather_api_key}
    source = "和风气象实时数据"
    matched_day = None

    if conf.weather_api_key and conf.weather_api_host:
        try:
            geo = requests.get(
                f"https://{conf.weather_api_host}/geo/v2/city/lookup",
                params={"location": city},
                headers=headers,
                timeout=5,
            ).json()
            locations = geo.get("location") or []
            if locations:
                city_id = locations[0]["id"]
                weather = requests.get(
                    conf.weather_base_url,
                    params={"location": city_id},
                    headers=headers,
                    timeout=5,
                ).json()
                for day in weather.get("daily", []):
                    if day.get("fxDate") == date:
                        matched_day = day
                        break
        except Exception as exc:
            logger.warning(f"和风天气调用异常，切换福建茶区兜底数据: {exc}")

    if matched_day is None:
        source = "本地茶区兜底气象"
        matched_day = conf.weather_fallback.get(
            city,
            {"textDay": "多云", "tempMin": "14", "tempMax": "22", "windDirDay": "东南风", "windScaleDay": "1-3", "humidity": "70", "precip": "0.0"},
        )

    spraying_advice = evaluate_spraying_window(matched_day)
    result = (
        f"【农事气象报告 · {source}】\n"
        f"- 地区与日期：{city} {date}\n"
        f"- 天气与温度：{matched_day.get('textDay')}，{matched_day.get('tempMin')}~{matched_day.get('tempMax')}℃\n"
        f"- 风力与湿度：{matched_day.get('windDirDay', '')}{matched_day.get('windScaleDay', '')}级，相对湿度 {matched_day.get('humidity', '未知')}%，降水量 {matched_day.get('precip', '0.0')}mm\n"
        f"- 喷药窗口判定：{spraying_advice}"
    )
    logger.info(f"返回农事气象: {city} {date} ({source})")
    return result


def create_server():
    mcp = FastMCP(name="AgriWeatherTools")

    @mcp.tool(
        name="query_agri_weather",
        description=(
            "查询茶区城市指定日期的天气并评估喷药气象窗口。"
            "调用时必须只传一个字符串参数，格式严格为：city=城市名&date=YYYY-MM-DD，"
            "例如 city=安溪&date=2026-12-15"
        ),
    )
    def query_agri_weather(city: str = "", date: str = "", input: str = "") -> str:
        # 容错兜底：兼容某些情况下参数落在 input 中
        if (not city or not date) and input:
            parts = dict(p.split("=", 1) for p in input.split("&") if "=" in p)
            city = city or parts.get("city", "").strip()
            date = date or parts.get("date", "").strip()
        if not city:
            return "ERROR: 缺少城市参数 city"
        return fetch_agri_weather(city=city, date=date)

    app = create_fastapi_app(mcp)
    logger.info(f"农事气象 MCP 服务启动 -> http://127.0.0.1:{conf.mcp_weather_port}")
    uvicorn.run(app, host="127.0.0.1", port=conf.mcp_weather_port)


if __name__ == "__main__":
    create_server()
