#!/usr/bin/env python3
"""Sub2API upstream balance alerts. Python 3.10+, standard library only."""

from __future__ import annotations

import argparse
import datetime as dt
import decimal
from email.message import EmailMessage
import json
import os
from pathlib import Path
import re
import smtplib
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

D = decimal.Decimal
LABEL = ("正常", "普通预警", "紧急预警")
ORIGIN = {"wallet": "钱包余额", "quota": "密钥剩余额度", "subscription": "订阅剩余额度"}


class Invalid(ValueError):
    pass


def need(ok, message):
    if not ok:
        raise Invalid(message)


def amount(v):
    need(type(v) in (int, float, D), "金额需要 JSON 数值")
    x = D(str(v))
    need(x.is_finite() and x.copy_abs() <= 10**12, "金额超出范围")
    return x


def validate_response(data):
    need(isinstance(data, dict), "无效响应")
    code = data.get("code", 0)
    need(
        type(code) is int
        and code in (0, 200)
        and data.get("success", True) is True
        and not data.get("error"),
        "上游报告请求失败",
    )
    need(
        data.get("isValid", True) is True
        and data.get("status") not in ("disabled", "expired", "error", "failed", "inactive"),
        "密钥失效",
    )


def parse(data):
    validate_response(data)
    if isinstance(data.get("data"), dict):
        data = data["data"]
        validate_response(data)
    need(data.get("unit") == "USD", "余额单位需为 USD")
    if data.get("balance") is not None:
        return "wallet", amount(data["balance"])
    if data.get("mode") == "quota_limited" and isinstance(data.get("quota"), dict):
        need(data["quota"].get("unit", "USD") == "USD", "额度单位不匹配")
        return "quota", amount(data["quota"].get("remaining"))
    if isinstance(data.get("subscription"), dict):
        value = amount(data.get("remaining"))
        need(value >= 0, "订阅无有限余额")
        return "subscription", value
    raise Invalid("上游未提供有限余额")


def secret(name):
    need(
        isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name), "请配置环境变量名"
    )
    value = os.environ.get(name, "")
    need(value and not any(x in value for x in "\r\n"), "缺少有效的环境变量")
    return value


def address(url, allow_query=False):
    need(isinstance(url, str), "请设置 HTTPS 地址")
    u = urllib.parse.urlsplit(url)
    need(
        u.scheme == "https"
        and u.hostname
        and u.username is None
        and u.password is None
        and not u.fragment
        and (allow_query or not u.query)
        and not re.search(r"[\x00-\x20\\]", url),
        "地址必须是无用户信息的 HTTPS 地址",
    )
    return url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, headers, body=None):
    opener = urllib.request.build_opener(NoRedirect())
    req = urllib.request.Request(url, data=body, headers=headers)
    with opener.open(req, timeout=12) as response:
        need(200 <= response.status < 300, "HTTP 请求失败")
        payload = response.read(1048577)
        need(len(payload) <= 1048576, "响应过长")
    return json.loads(payload, parse_float=D) if payload else None


def fetch(site):
    endpoint = address(site["url"]).rstrip("/")
    if not endpoint.endswith("/v1/usage"):
        endpoint = endpoint.removesuffix("/v1") + "/v1/usage"
    return parse(
        request(
            endpoint + "?days=1",
            {
                "Accept": "application/json",
                "Authorization": "Bearer " + secret(site["key_env"]),
                "User-Agent": "yeclaw-balance/0.2.32",
            },
        )
    )


def send(channel, title, text):
    if channel["type"] == "dingtalk":
        payload = {"msgtype": "text", "text": {"content": title + "\n" + text}}
        result = request(
            address(secret(channel["url_env"]), True),
            {"Content-Type": "application/json"},
            json.dumps(payload, ensure_ascii=False).encode(),
        )
        need(
            isinstance(result, dict)
            and type(result.get("errcode")) is int
            and result["errcode"] == 0,
            "机器人未确认接收",
        )
        return
    recipients = [s.strip() for s in secret(channel["to_env"]).split(",") if s.strip()]
    need(recipients, "缺少收件人")
    msg = EmailMessage()
    msg["From"] = secret(channel["from_env"])
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = title
    msg.set_content(text)
    ctx = ssl.create_default_context()
    starttls = channel.get("starttls", False)
    port = channel.get("port", 587 if starttls else 465)
    host = channel["host"]
    smtp = (
        smtplib.SMTP(host, port, timeout=12)
        if starttls
        else smtplib.SMTP_SSL(host, port, timeout=12, context=ctx)
    )
    with smtp as client:
        if starttls:
            client.starttls(context=ctx)
        client.login(secret(channel["user_env"]), secret(channel["password_env"]))
        need(not client.send_message(msg), "部分收件人未接受")


def config(obj):
    need(isinstance(obj, dict), "配置应为 JSON 对象")
    period = obj.get("interval_seconds", 300)
    need(type(period) is int and 30 <= period <= 86400, "间隔须为 30 至 86400 秒")
    need(isinstance(obj.get("sites"), list) and obj["sites"], "至少配置一个上游")
    need(isinstance(obj.get("channels"), list), "channels 应为列表")
    for items in (obj["sites"], obj["channels"]):
        ids = set()
        for item in items:
            need(
                isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", item["id"])
                and item["id"] not in ids,
                "编号缺失、重复或格式错误",
            )
            ids.add(item["id"])
    for site in obj["sites"]:
        need(0 <= amount(site["critical"]) < amount(site["warning"]), "阈值应为 0 ≤ 紧急 < 普通")
        address(site["url"])
        need(site["source"] in ORIGIN, "请明确余额类型")
        need(
            isinstance(site.get("name", site["id"]), str)
            and not re.search(r"[\r\n]", site.get("name", "")),
            "名称不能换行",
        )
        need(
            isinstance(site.get("key_env"), str)
            and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", site["key_env"]),
            "请指定 API 密钥变量",
        )
    for ch in obj["channels"]:
        need(ch["type"] in ("dingtalk", "smtp"), "仅支持 SMTP 和钉钉")
        keys = (
            ["url_env"]
            if ch["type"] == "dingtalk"
            else ["user_env", "password_env", "from_env", "to_env"]
        )
        for key in keys:
            need(
                isinstance(ch.get(key), str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", ch[key]),
                "通知变量名无效",
            )
        if ch["type"] == "smtp":
            need(
                type(ch.get("starttls", False)) is bool
                and isinstance(ch.get("host"), str)
                and bool(ch["host"])
                and type(ch.get("port", 465)) is int
                and 1 <= ch.get("port", 465) <= 65535,
                "无效的 SMTP 配置",
            )
    return obj


def open_db(path):
    db = sqlite3.connect(path, timeout=5)
    db.execute("""CREATE TABLE IF NOT EXISTS delivered (
        site TEXT, source TEXT, channel TEXT, level INTEGER NOT NULL,
        PRIMARY KEY(site, source, channel))""")
    db.commit()
    return db


def action(previous, level):
    if previous == 0:
        return "告警" if level else None
    if level == 0:
        return "恢复"
    if level > previous:
        return "升级"
    return None


def cycle(settings, db=None, reader=fetch, sender=send):
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    report = {"checked_at": now, "notify": db is not None, "sites": [], "errors": 0}
    for site in settings["sites"]:
        row = {"id": site["id"], "notices": []}
        report["sites"].append(row)
        try:
            source, value = reader(site)
            need(source == site["source"], "余额来源改变，已暂停通知")
            level = (
                2
                if value <= amount(site["critical"])
                else (1 if value <= amount(site["warning"]) else 0)
            )
            row.update(source=source, amount=str(value), level=LABEL[level])
        except Exception as exc:
            row.update(error=str(exc) if isinstance(exc, Invalid) else "余额请求失败", level="未知")
            report["errors"] += 1
            continue
        if db is None:
            continue
        for ch in settings["channels"]:
            key = (site["id"], source, ch["id"])
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    last = db.execute(
                        "SELECT level FROM delivered WHERE site=? AND source=? AND channel=?", key
                    ).fetchone()
                    prev = last[0] if last else 0
                    transition = action(prev, level)
                    if transition:
                        label = "余额恢复" if level == 0 else LABEL[level]
                        title = f"[{label}] {site.get('name', site['id'])}"
                        body = f"{ORIGIN[source]} USD {value:.2f}\n普通线 {site['warning']}，紧急线 {site['critical']}\n{now}"
                        sender(ch, title, body)
                        row["notices"].append({"channel": ch["id"], "event": transition})
                    if level != prev:
                        db.execute(
                            "INSERT OR REPLACE INTO delivered VALUES(?,?,?,?)", (*key, level)
                        )
            except Exception:
                row["notices"].append({"channel": ch["id"], "event": "待重试"})
                report["errors"] += 1
    return report


def main():
    p = argparse.ArgumentParser(description="检查 Sub2API 上游余额，默认只读并打印结果")
    p.add_argument("config", type=Path)
    p.add_argument("--notify", action="store_true", help="启用实际通知和 SQLite 去重")
    p.add_argument("--state", type=Path, default=Path("balances.sqlite3"))
    p.add_argument("--loop", action="store_true", help="循环检查")
    p.add_argument("--demo", action="store_true", help="使用离线样例，禁止发信")
    args = p.parse_args()
    need(not args.demo or not (args.loop or args.notify), "演示请单次离线运行")
    settings = config(json.loads(args.config.read_text(encoding="utf-8-sig"), parse_float=D))
    need(not args.notify or settings["channels"], "启用通知时至少配置一个渠道")
    reader = (lambda s: (s["source"], amount(s["demo_balance"]))) if args.demo else fetch
    db = open_db(args.state) if args.notify else None
    try:
        while True:
            report = cycle(settings, db, reader)
            print(json.dumps(report, ensure_ascii=False), flush=True)
            if not args.loop:
                return int(report["errors"] > 0)
            time.sleep(settings.get("interval_seconds", 300))
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Invalid as exc:
        sys.exit(str(exc))
    except (KeyError, ValueError, TypeError, OSError, sqlite3.Error, decimal.DecimalException):
        sys.exit("请检查 JSON 配置、文件权限和状态数据库")
    except KeyboardInterrupt:
        sys.exit(0)
