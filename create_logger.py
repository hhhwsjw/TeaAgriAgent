"""
茶农智脑 (TeaAgriAgent) —— 统一日志模块
同时输出到控制台与 logs/app.log，支持多进程/多微服务区分来源。
"""

import logging
import os
from config import Config


def get_logger(name: str = "TeaAgriAgent") -> logging.Logger:
    conf = Config()
    os.makedirs(conf.log_dir, exist_ok=True)

    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)-20s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setFormatter(formatter)

    file_handler = logging.FileHandler(conf.log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)

    logger.addHandler(console)
    logger.addHandler(file_handler)
    return logger
