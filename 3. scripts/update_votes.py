#!/usr/bin/env python3
"""
izna giveaway tracker — vote 列（F列）自動更新スクリプト

やること:
  1. スプレッドシート（シート1）を Google Sheets API で読む
  2. status が "archive" 以外の行について、link 列（D列）から X ポストIDを抽出
  3. X API で public_metrics を取得
  4. vote 列（F列）に reply_count（既定）を書き戻す

数え方の切り替え:
  I列に "metric" という見出しを置き、行ごとに
    reply  … 返信数（証明リプライ数）※空欄ならこれ
    rt     … リポスト数
    sum    … 返信数 + リポスト数
  と書くと出し分けできます。I列が無ければ全行 reply 扱いです。

対象外（自動で触らない）:
  - status が "archive" の行
  - link が X のポストURLでない行（Kooky 等の外部サイト）→ 手動のまま

必要な環境変数（GitHub Secrets に登録）:
  X_BEARER_TOKEN              X API の Bearer Token
  GOOGLE_SERVICE_ACCOUNT_JSON サービスアカウント鍵JSONの中身そのもの
  SPREADSHEET_ID              対象スプレッドシートのID
"""

import json
import os
import re
import sys
import urllib.request
import urllib.parse

from google.oauth2 import service_account
from google.auth.transport.requests import Request as GoogleRequest

SHEET_NAME = "シート1"
STATUS_URL_RE = re.compile(r"(?:x\.com|twitter\.com)/[^/]+/status/(\d+)")

X_BEARER_TOKEN = os.environ["X_BEARER_TOKEN"]
SPREADSHEET_ID = os.environ["SPREADSHEET_ID"]
SA_JSON = os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]


def sheets_service_token() -> str:
    info = json.loads(SA_JSON)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    creds.refresh(GoogleRequest())
    return creds.token


def sheets_get(token: str, range_a1: str):
    url = (
        f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}"
        f"/values/{urllib.parse.quote(range_a1, safe='')}"
    )
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req) as resp:
        return json.load(resp).get("values", [])


def sheets_batch_update(token: str, updates: list[dict]):
    url = (
        f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}"
        "/values:batchUpdate"
    )
    body = json.dumps(
        {"valueInputOption": "RAW", "data": updates}
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)


def fetch_metrics(post_ids: list[str]) -> dict[str, dict]:
    """X API で複数ポストの public_metrics をまとめて取得（100件/リクエスト）。"""
    result: dict[str, dict] = {}
    for i in range(0, len(post_ids), 100):
        chunk = post_ids[i : i + 100]
        qs = urllib.parse.urlencode(
            {"ids": ",".join(chunk), "tweet.fields": "public_metrics"}
        )
        req = urllib.request.Request(
            f"https://api.x.com/2/tweets?{qs}",
            headers={"Authorization": f"Bearer {X_BEARER_TOKEN}"},
        )
        with urllib.request.urlopen(req) as resp:
            payload = json.load(resp)
        for tweet in payload.get("data", []):
            result[tweet["id"]] = tweet.get("public_metrics", {})
        for err in payload.get("errors", []):
            print(f"warn: tweet {err.get('resource_id')} - {err.get('title')}",
                  file=sys.stderr)
    return result


def pick_metric(metrics: dict, mode: str) -> int:
    reply = metrics.get("reply_count", 0)
    rt = metrics.get("retweet_count", 0)
    if mode == "rt":
        return rt
    if mode == "sum":
        return reply + rt
    return reply  # 既定: 証明リプライ数


def main() -> None:
    token = sheets_service_token()
    rows = sheets_get(token, f"{SHEET_NAME}!A1:I1000")
    if not rows:
        print("sheet is empty")
        return

    header = [h.strip().lower() for h in rows[0]]
    col = {name: idx for idx, name in enumerate(header)}
    # 想定: title, points, deadline, link, minimum, vote, ID, status, (metric)
    link_i = col.get("link", 3)
    vote_i = col.get("vote", 5)
    status_i = col.get("status", 7)
    metric_i = col.get("metric")  # 無ければ None

    targets = []  # (row_number_1based, post_id, metric_mode)
    for r, row in enumerate(rows[1:], start=2):
        def cell(idx):
            return row[idx] if idx is not None and idx < len(row) else ""

        if str(cell(status_i)).strip().lower() == "archive":
            continue
        m = STATUS_URL_RE.search(str(cell(link_i)))
        if not m:
            continue  # X以外のリンクは手動運用のまま
        mode = str(cell(metric_i)).strip().lower() if metric_i is not None else ""
        if mode not in ("reply", "rt", "sum"):
            mode = "reply"
        targets.append((r, m.group(1), mode))

    if not targets:
        print("no open X rows")
        return

    unique_ids = sorted({pid for _, pid, _ in targets})
    metrics = fetch_metrics(unique_ids)

    updates = []
    for row_no, pid, mode in targets:
        if pid not in metrics:
            print(f"row {row_no}: post {pid} not found (deleted/protected?), skip")
            continue
        value = pick_metric(metrics[pid], mode)
        updates.append(
            {"range": f"{SHEET_NAME}!F{row_no}", "values": [[value]]}
        )
        print(f"row {row_no}: post {pid} [{mode}] -> {value}")

    if updates:
        sheets_batch_update(token, updates)
        print(f"updated {len(updates)} cell(s)")
    else:
        print("nothing to update")


if __name__ == "__main__":
    main()
