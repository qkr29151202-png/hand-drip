#!/usr/bin/env python3
"""커피&와인 빠른 반영 CLI — Firestore `fitness-log-bf1c3` coffee_wine/main

문서 coffee_wine/main
  beans      등록 원두 배열 (id·name·roaster·roast·process·note·active)
  brewLogs   추출 기록 배열 (bean·roaster·roastLabel·processLabel·mode·methodLabel·ratio·
             overnightRatio·coffeeG·waterMl·temp·dial·time·rating·memo·date ...)
  wineMemos  와인별 '도협 메모' { "와인명": "메모" }

Firestore REST(열린 경로, 인증 없음)로 읽고,
쓰기는 항상 `documents:commit` + `updateMask`(바꿀 필드만) + `currentDocument.updateTime`
선조건으로만 한다. 반영 뒤 문서를 다시 읽어 바뀐 필드가 기대값과 같은지 검증한다.
`--dry-run` 은 조회·계획만 하고 아무것도 쓰지 않는다.

서브커맨드
  list                    원두·추출 기록·와인 메모 현황 출력 [--json]
  seed [--force]          문서가 없으면 초기 시드(원두 3종·기록 2건) 생성.
                          --force 는 문서를 시드 상태로 덮어쓴다(테스트 정리용).
  add-bean                원두 추가 — 사진 보고 받은 원두명·로스터리·배전도·가공을 등록
      --name 원두명 --roaster 로스터리 --roast light|medium|mediumdark|dark
      --process washed|natural|honey|anaerobic [--note 메모] [--id id] [--replace]
  update-bean --match <id|이름 일부> [--name ..] [--roaster ..] [--roast ..]
              [--process ..] [--note ..] [--active true|false]
  remove-bean --match <id|이름 일부>      원두 삭제 (정확히 1건일 때만)
  add-log                 추출 기록 1건 추가
      --bean <원두 id|이름 일부>  (생략하면 --roast·--process 로 '직접 조합' 기록)
      [--mode hot|ice|overnight] [--method basic|jeong2m|hoffmann|scottRao|katsuya46|
       compBypass|osmotic 또는 한글 이름] [--ratio 15] [--ml 300] [--coffee g]
      [--temp "90~91"] [--dial 12] [--time "2:30"] [--goal-time "2:00~2:30"]
      [--rating "딱 좋음"] [--memo "특이사항"] [--date "YYYY-MM-DD HH:MM"]
  remove-log --match <id|날짜·원두·메모 일부>   추출 기록 삭제 (정확히 1건일 때만)

공통 옵션
  --dry-run   조회·계획만 출력하고 쓰지 않음
  --json      결과를 한 줄 JSON으로 출력

예)
  python3 coffee_quick.py list
  python3 coffee_quick.py seed
  python3 coffee_quick.py add-bean --name "모모스 에스쇼콜라" --roaster "모모스커피" --roast mediumdark --process natural --note "다크초콜릿 · 견과류 · 산미 적음"
  python3 coffee_quick.py add-bean --name "에티오피아 구지" --roaster "프릳츠" --roast light --process washed
  python3 coffee_quick.py add-log --bean momos --mode hot --method jeong2m --ratio 13 --ml 260 --rating "딱 좋음" --memo "분쇄도 15, 2:00 컷 깔끔"
  python3 coffee_quick.py remove-log --match seed-1
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

PROJECT_ID = "fitness-log-bf1c3"
DATABASE = "(default)"
API_KEY = "AIzaSyAVvDRCQcVwuEeR61Nwb_sHtRiHk9pBIqU"
KST = ZoneInfo("Asia/Seoul")

DOC_PATH = "coffee_wine/main"
BASE = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/{DATABASE}/documents"
DOC_NAME = f"projects/{PROJECT_ID}/databases/{DATABASE}/documents/{DOC_PATH}"

ROAST_LABELS = {"light": "약배전", "medium": "중배전", "mediumdark": "중강배전", "dark": "강배전"}
PROCESS_LABELS = {"washed": "워시드", "natural": "내추럴", "honey": "허니", "anaerobic": "무산소"}
PROCESS_DELTA = {
    "washed": {"temp": 0, "dial": 0},
    "natural": {"temp": -1, "dial": 1},
    "honey": {"temp": -1, "dial": 0},
    "anaerobic": {"temp": -2, "dial": 1},
}
ROAST_BASE = {
    "light": {"temp": 93, "dialHot": 11},
    "medium": {"temp": 91, "dialHot": 11},
    "mediumdark": {"temp": 89, "dialHot": 12},
    "dark": {"temp": 85, "dialHot": 14},
}
ROAST_ALIASES = {
    "light": "light", "약배전": "light", "라이트": "light",
    "medium": "medium", "중배전": "medium",
    "mediumdark": "mediumdark", "medium_dark": "mediumdark", "medium-dark": "mediumdark",
    "중강배전": "mediumdark", "중강": "mediumdark",
    "dark": "dark", "강배전": "dark",
}
PROCESS_ALIASES = {
    "washed": "washed", "워시드": "washed",
    "natural": "natural", "내추럴": "natural",
    "honey": "honey", "허니": "honey",
    "anaerobic": "anaerobic", "무산소": "anaerobic",
}
METHOD_LABELS = {
    "basic": "기본 2~3푸어", "기본": "기본 2~3푸어",
    "hoffmann": "호프만 5푸어", "호프만": "호프만 5푸어", "제임스 호프만": "호프만 5푸어",
    "scottrao": "스콧 라오 스핀", "스콧 라오": "스콧 라오 스핀", "스콧라오": "스콧 라오 스핀",
    "katsuya46": "카츠야 4:6", "카츠야": "카츠야 4:6", "테츠 카츠야": "카츠야 4:6",
    "compbypass": "대회식 바이패스", "대회식 바이패스": "대회식 바이패스",
    "osmotic": "오스모틱 플로우", "오스모틱": "오스모틱 플로우", "오스모틱 플로우": "오스모틱 플로우",
    "jeong2m": "정인성 2분", "정인성 2분": "정인성 2분", "정인성": "정인성 2분",
}
MODE_LABELS = {"hot": "HOT", "ice": "ICE", "overnight": "전날밤", "전날밤": "전날밤", "HOT": "HOT", "ICE": "ICE"}

SEED_BEANS = [
    {
        "id": "yirgacheffe", "name": "예가체프", "roaster": "HIT COFFEE ROASTERS",
        "roast": "light", "process": "washed", "note": "", "active": True,
    },
    {
        "id": "kirkland", "name": "커클랜드 디카페인", "roaster": "코스트코",
        "roast": "dark", "process": "washed", "note": "1:18 가수 추천", "active": True,
    },
    {
        "id": "momos", "name": "모모스 에스쇼콜라", "roaster": "모모스커피",
        "roast": "mediumdark", "process": "natural", "note": "다크초콜릿 · 견과류 · 산미 적음", "active": True,
    },
]

SEED_LOGS = [
    {
        "id": "seed-1", "date": "2026-12-20",
        "bean": "예가체프", "beanId": "yirgacheffe", "roaster": "HIT COFFEE ROASTERS",
        "roastKey": "light", "processKey": "washed", "roastLabel": "약배전", "processLabel": "워시드",
        "mode": "HOT", "methodLabel": "기본 2~3푸어",
        "ratio": 15, "overnightRatio": None, "coffeeG": 33.5, "waterMl": 500,
        "temp": "93~94", "dial": 12, "time": "3:07", "goalTime": "3:00~3:20",
        "rating": "딱 좋음", "memo": "3:07 / 499.1g 완벽 추출",
    },
    {
        "id": "seed-2", "date": "2026-12-20",
        "bean": "커클랜드 디카페인", "beanId": "kirkland", "roaster": "코스트코",
        "roastKey": "dark", "processKey": "washed", "roastLabel": "강배전", "processLabel": "워시드",
        "mode": "HOT", "methodLabel": "기본 2~3푸어",
        "ratio": 15, "overnightRatio": None, "coffeeG": 20, "waterMl": 300,
        "temp": "85~86", "dial": 15, "time": "", "goalTime": "2:00~2:30",
        "rating": "진함", "memo": "농도 셈 → 다음엔 1:16 · 88°C 또는 가수 25ml",
    },
]


class UserError(Exception):
    """사용자가 고칠 수 있는 오류 (종료 코드 2)."""


# ---------------------------------------------------------------------------
# Firestore 값 <-> Python 값
# ---------------------------------------------------------------------------
def fs_to_py(v):
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:
        return v["stringValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "booleanValue" in v:
        return bool(v["booleanValue"])
    if "nullValue" in v:
        return None
    if "timestampValue" in v:
        return v["timestampValue"]
    if "mapValue" in v:
        return {k: fs_to_py(x) for k, x in (v["mapValue"].get("fields") or {}).items()}
    if "arrayValue" in v:
        return [fs_to_py(x) for x in (v["arrayValue"].get("values") or [])]
    return None


def py_to_fs(v):
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return {"integerValue": str(int(round(v)))}
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, list):
        return {"arrayValue": {"values": [py_to_fs(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {k: py_to_fs(x) for k, x in v.items() if x is not None or True}}}
    raise TypeError(f"Firestore로 인코딩할 수 없는 값: {type(v).__name__} {v!r}")


def encode_fields(data: dict) -> dict:
    return {k: py_to_fs(v) for k, v in (data or {}).items()}


def decode_doc(doc: dict) -> dict:
    return {k: fs_to_py(v) for k, v in (doc.get("fields") or {}).items()}


# ---------------------------------------------------------------------------
# Firestore REST
# ---------------------------------------------------------------------------
def fetch_doc():
    url = f"{BASE}/{DOC_PATH}?key={urllib.parse.quote(API_KEY)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            doc = json.loads(res.read().decode("utf-8"))
            return {"data": decode_doc(doc), "updateTime": doc.get("updateTime")}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Firestore GET HTTP {e.code}: {body[:600]}")


def commit_doc(data: dict, update_time: str | None = None, mask_paths: list[str] | None = None,
               must_not_exist: bool = False) -> dict:
    write = {
        "update": {"name": DOC_NAME, "fields": encode_fields(data)},
    }
    if mask_paths:
        write["updateMask"] = {"fieldPaths": mask_paths}
    if must_not_exist:
        write["currentDocument"] = {"exists": False}
    elif update_time:
        write["currentDocument"] = {"updateTime": update_time}
    body = {"writes": [write]}
    url = f"{BASE}:commit?key={urllib.parse.quote(API_KEY)}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        if e.code == 409 or "FAILED_PRECONDITION" in text or "ALREADY_EXISTS" in text:
            raise RuntimeError(
                "문서가 그사이 바뀌었습니다(updateTime 선조건 불일치). 다시 조회해 최신 문서 기준으로 실행하세요."
            )
        raise RuntimeError(f"Firestore commit HTTP {e.code}: {text[:800]}")


def now_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def norm_roast(raw: str) -> str:
    key = str(raw or "").strip()
    hit = ROAST_ALIASES.get(key) or ROAST_ALIASES.get(key.lower()) or ROAST_ALIASES.get(key.replace("_", "").lower())
    if not hit:
        raise UserError(f"배전도 값이 올라. light | medium | mediumdark | dark 중 하나(또는 약배전·중배전·중강배전·강배전): {raw!r}")
    return hit


def norm_process(raw: str) -> str:
    key = str(raw or "").strip()
    hit = PROCESS_ALIASES.get(key) or PROCESS_ALIASES.get(key.lower())
    if not hit:
        raise UserError(f"가공 값이 올라. washed | natural | honey | anaerobic 중 하나(또는 워시드·내추럴·허니·무산소): {raw!r}")
    return hit


def norm_method(raw: str | None) -> str:
    if not raw:
        return "기본 2~3푸어"
    key = str(raw).strip()
    hit = METHOD_LABELS.get(key) or METHOD_LABELS.get(key.lower()) or METHOD_LABELS.get(key.replace(" ", "").lower())
    if not hit:
        raise UserError(
            "방식 값이 올라. basic | jeong2m | hoffmann | scottRao | katsuya46 | compBypass | osmotic "
            f"(또는 기본·정인성 2분·호프만·스콧 라오·카츠야·대회식 바이패스·오스모틱): {raw!r}"
        )
    return hit


def computed_temp(roast: str, process: str) -> str:
    low = max(83, ROAST_BASE[roast]["temp"] + PROCESS_DELTA[process]["temp"])
    return f"{low}~{low + 1}"


def computed_dial(roast: str, process: str) -> int:
    """앱(buildCustomBean)과 같은 '오른쪽 N번째 점' 번호."""
    dial_hot = min(15, ROAST_BASE[roast]["dialHot"] + PROCESS_DELTA[process]["dial"])
    return dial_hot + 1


def load_doc(required: bool = True):
    doc = fetch_doc()
    if doc is None and required:
        raise UserError("coffee_wine/main 문서가 아직 없어. 먼저 `coffee_quick.py seed` 로 초기 시드를 만들어 줘.")
    return doc


def save_and_verify(doc: dict, updates: dict, title: str) -> dict:
    """updates: {필드: 값} 을 한 번의 commit(updateMask + updateTime 선조건)으로 반영하고 재조회로 검증."""
    payload = dict(updates)
    payload["updatedAt"] = now_iso()
    commit_doc(payload, update_time=doc["updateTime"], mask_paths=list(payload.keys()))
    after = fetch_doc()
    if after is None:
        raise RuntimeError("검증 실패: 커밋 뒤 문서를 다시 읽지 못했습니다.")
    for key, want in updates.items():
        got = after["data"].get(key)
        if isinstance(want, float):
            ok = isinstance(got, (int, float)) and abs(float(got) - want) < 1e-9
        else:
            ok = got == want
        if not ok:
            raise RuntimeError(f"검증 실패: {key} 기대 {want!r} / 실제 {got!r}")
    print(f"검증   ✓ {title} — {', '.join(updates.keys())}")
    print(f"문서   updateTime {after['updateTime']}")
    return after


def out_json(obj):
    print(json.dumps(obj, ensure_ascii=False))


def find_one(items, match: str, label: str):
    m = (match or "").strip()
    if not m:
        raise UserError(f"{label} 검색어(--match)가 비어 있어.")
    exact = [x for x in items if str(x.get("id", "")) == m or str(x.get("name", "")) == m]
    if len(exact) == 1:
        return exact[0], []
    low = m.lower()
    hits = [
        x for x in items
        if low in str(x.get("id", "")).lower() or low in str(x.get("name", "")).lower()
        or low in str(x.get("bean", "")).lower() or low in str(x.get("date", "")).lower()
        or low in str(x.get("memo", "")).lower()
    ]
    if len(hits) == 1:
        return hits[0], []
    if not hits:
        raise UserError(f"{label}에서 '{match}' 와 맞는 항목이 없어.")
    raise UserError(
        f"{label}에서 '{match}' 가 {len(hits)}건과 맞아. 하나로 좁혀서 다시 실행해 줘:\n"
        + "\n".join(
            f"  - {x.get('id')} · {x.get('name') or x.get('bean')} · {x.get('date', '')} · {x.get('memo', '')[:30]}"
            for x in hits
        )
    )


def bean_view(b: dict) -> dict:
    roast = b.get("roast", "")
    process = b.get("process", "")
    return {
        **b,
        "roastLabel": ROAST_LABELS.get(roast, roast),
        "processLabel": PROCESS_LABELS.get(process, process),
    }


# ---------------------------------------------------------------------------
# 서브커맨드
# ---------------------------------------------------------------------------
def cmd_list(args) -> int:
    doc = fetch_doc()
    if doc is None:
        print("문서   coffee_wine/main 이 아직 없어 (404). `coffee_quick.py seed` 로 초기 시드를 만들 수 있어.")
        if args.json:
            out_json({"exists": False, "beans": [], "brewLogs": [], "wineMemos": {}})
        return 0
    data = doc["data"]
    beans = data.get("beans") or []
    logs = data.get("brewLogs") or []
    memos = data.get("wineMemos") or {}
    if args.json:
        out_json({"exists": True, "updateTime": doc["updateTime"], **data})
        return 0
    print(f"문서   {DOC_PATH} · updateTime {doc['updateTime']}")
    print(f"원두   {len(beans)}종")
    for b in beans:
        v = bean_view(b)
        active = "" if b.get("active", True) else "  (inactive)"
        note = f"  · {b.get('note')}" if b.get("note") else ""
        print(f"  - [{b.get('id')}] {b.get('name')} / {b.get('roaster', '')} / {v['roastLabel']}({b.get('roast')}) · {v['processLabel']}({b.get('process')}){note}{active}")
    print(f"기록   {len(logs)}건")
    for l in logs[:8]:
        ratio = f"1:{l.get('ratio')}" if l.get("ratio") else (l.get("volume") or "")
        if l.get("overnightRatio"):
            ratio = f"전날밤 1:{l.get('overnightRatio')} → 1:{l.get('ratio')}"
        dose = f"{l.get('coffeeG')}g → {l.get('waterMl')}ml" if l.get("coffeeG") is not None else ""
        tags = " · ".join(x for x in [l.get("roastLabel"), l.get("processLabel")] if x)
        print(
            f"  - [{l.get('id')}] {l.get('date', '')} | {l.get('bean', '')} {('(' + tags + ')') if tags else ''} | "
            f"{l.get('mode', '')} {l.get('methodLabel', '')} | {ratio} {dose} | {l.get('rating', '')} | {l.get('memo', '')}"
        )
    print(f"와인 메모   {len(memos)}개")
    for k, v in memos.items():
        print(f"  - {k}: {v!r}")
    return 0


def _seed_payload():
    return {
        "beans": [dict(b) for b in SEED_BEANS],
        "brewLogs": [dict(l) for l in SEED_LOGS],
        "wineMemos": {},
        "updatedAt": now_iso(),
    }


def cmd_seed(args) -> int:
    doc = fetch_doc()
    payload = _seed_payload()
    if doc is not None and not args.force:
        print("문서   coffee_wine/main 이 이미 있어 (건드리지 않음). 시드로 덮어쓰려면 --force.")
        return 0
    if args.dry_run:
        print("계획   [dry-run] 시드 문서 " + ("덮어쓰기" if doc else "생성"))
        out_json(payload)
        return 0
    if doc is None:
        commit_doc(payload, mask_paths=list(payload.keys()), must_not_exist=True)
    else:
        commit_doc(payload, update_time=doc["updateTime"], mask_paths=list(payload.keys()))
    after = fetch_doc()
    if after is None:
        raise RuntimeError("검증 실패: 시드 뒤 문서를 다시 읽지 못했습니다.")
    ok = (len(after["data"].get("beans") or []) == len(SEED_BEANS)
          and len(after["data"].get("brewLogs") or []) == len(SEED_LOGS))
    if not ok:
        raise RuntimeError(f"검증 실패: 시드 뒤 문서가 기대와 달라. {after['data']}")
    print(f"시드   ✓ 원두 {len(SEED_BEANS)}종 · 기록 {len(SEED_LOGS)}건 · 와인 메모 0개")
    print(f"문서   updateTime {after['updateTime']}")
    return 0


def cmd_add_bean(args) -> int:
    roast = norm_roast(args.roast)
    process = norm_process(args.process)
    name = (args.name or "").strip()
    roaster = (args.roaster or "").strip()
    note = (args.note or "").strip()
    if not name:
        raise UserError("--name 원두명은 꼭 필요해.")
    bean_id = (args.id or "").strip() or "bean-" + hashlib.sha1(f"{name}|{roaster}".encode("utf-8")).hexdigest()[:6]
    bean = {
        "id": bean_id, "name": name, "roaster": roaster,
        "roast": roast, "process": process, "note": note, "active": True,
    }
    doc = load_doc(required=True)
    beans = list(doc["data"].get("beans") or [])
    same = [i for i, b in enumerate(beans) if b.get("id") == bean_id or b.get("name") == name]
    if same and not args.replace:
        raise UserError(f"같은 원두가 이미 등록돼 있어: [{beans[same[0]].get('id')}] {beans[same[0]].get('name')}. 바꾸려면 --replace 또는 update-bean.")
    if same:
        beans[same[0]] = bean
        action = "수정"
    else:
        beans.append(bean)
        action = "추가"
    print(f"계획   원두 {action} [{bean_id}] {name} / {roaster} / {ROAST_LABELS[roast]} · {PROCESS_LABELS[process]}")
    if args.dry_run:
        out_json(bean)
        return 0
    save_and_verify(doc, {"beans": beans}, f"원두 {action} {name}")
    if args.json:
        out_json(bean)
    return 0


def cmd_update_bean(args) -> int:
    doc = load_doc(required=True)
    beans = [dict(b) for b in (doc["data"].get("beans") or [])]
    bean, _ = find_one(beans, args.match, "원두")
    idx = beans.index(bean)
    changed = {}
    if args.name is not None:
        beans[idx]["name"] = args.name.strip()
        changed["name"] = beans[idx]["name"]
    if args.roaster is not None:
        beans[idx]["roaster"] = args.roaster.strip()
        changed["roaster"] = beans[idx]["roaster"]
    if args.roast is not None:
        beans[idx]["roast"] = norm_roast(args.roast)
        changed["roast"] = beans[idx]["roast"]
    if args.process is not None:
        beans[idx]["process"] = norm_process(args.process)
        changed["process"] = beans[idx]["process"]
    if args.note is not None:
        beans[idx]["note"] = args.note.strip()
        changed["note"] = beans[idx]["note"]
    if args.active is not None:
        beans[idx]["active"] = args.active.lower() in ("1", "true", "yes", "y", "활성", "on")
        changed["active"] = beans[idx]["active"]
    if not changed:
        raise UserError("바꿀 필드가 없어. --name/--roaster/--roast/--process/--note/--active 중 하나 이상.")
    pretty = []
    for k, v in changed.items():
        if k == "roast":
            pretty.append(f"배전도 {ROAST_LABELS[v]}({v})")
        elif k == "process":
            pretty.append(f"가공 {PROCESS_LABELS[v]}({v})")
        else:
            pretty.append(f"{k}={v}")
    print(f"계획   원두 수정 [{bean.get('id')}] {bean.get('name')}: " + ", ".join(pretty))
    if args.dry_run:
        out_json(beans[idx])
        return 0
    save_and_verify(doc, {"beans": beans}, f"원두 수정 {bean.get('name')}")
    if args.json:
        out_json(beans[idx])
    return 0


def cmd_remove_bean(args) -> int:
    doc = load_doc(required=True)
    beans = [dict(b) for b in (doc["data"].get("beans") or [])]
    bean, _ = find_one(beans, args.match, "원두")
    print(f"계획   원두 삭제 [{bean.get('id')}] {bean.get('name')}")
    if args.dry_run:
        out_json(bean)
        return 0
    rest = [b for b in beans if b is not bean]
    save_and_verify(doc, {"beans": rest}, f"원두 삭제 {bean.get('name')}")
    if args.json:
        out_json(bean)
    return 0


def cmd_add_log(args) -> int:
    doc = load_doc(required=True)
    beans = doc["data"].get("beans") or []
    bean = None
    if args.bean and args.bean.strip().lower() not in ("custom", "직접조합", "직접 조합"):
        try:
            bean, _ = find_one(beans, args.bean, "원두")
        except UserError:
            raise
        roast = bean.get("roast")
        process = bean.get("process")
        if args.roast:
            roast = norm_roast(args.roast)
        if args.process:
            process = norm_process(args.process)
        bean_name = bean.get("name", "")
        bean_id = bean.get("id", "")
        roaster = bean.get("roaster", "")
    else:
        if not (args.roast and args.process):
            raise UserError("원두 없이 기록을 넣으려면 --roast 와 --process 를 같이 줘야 해.")
        roast = norm_roast(args.roast)
        process = norm_process(args.process)
        bean_name = f"{ROAST_LABELS[roast]} · {PROCESS_LABELS[process]}"
        bean_id = "custom"
        roaster = ""
    if roast not in ROAST_LABELS or process not in PROCESS_LABELS:
        raise UserError("원두에 배전도·가공 값이 없거나 올바르지 않아. update-bean 으로 먼저 채워 줘.")
    mode = MODE_LABELS.get(str(args.mode or "hot").strip(), None)
    if mode is None:
        raise UserError(f"--mode 는 hot | ice | overnight 중 하나: {args.mode!r}")
    ratio = int(args.ratio)
    if ratio < 10 or ratio > 20:
        raise UserError("--ratio 는 1:10~1:20 사이 정수로 줘.")
    ml = int(args.ml)
    coffee = args.coffee if args.coffee is not None else round(ml / ratio * 2) / 2
    coffee = float(coffee)
    if abs(coffee - round(coffee)) < 1e-9:
        coffee = int(round(coffee))
    overnight_ratio = None
    if mode == "전날밤":
        overnight_ratio = int(args.overnight_ratio) if args.overnight_ratio else 10
        if overnight_ratio >= ratio:
            raise UserError("--overnight-ratio(농축 배율)는 --ratio(최종 비율)보다 작아야 해.")
    date = (args.date or "").strip() or datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    log = {
        "id": (args.id or "").strip() or f"log-{int(time.time() * 1000)}",
        "date": date,
        "bean": bean_name,
        "beanId": bean_id,
        "roaster": roaster,
        "roastKey": roast,
        "processKey": process,
        "roastLabel": ROAST_LABELS[roast],
        "processLabel": PROCESS_LABELS[process],
        "mode": mode,
        "methodLabel": norm_method(args.method if mode != "전날밤" else (args.method or "basic")),
        "ratio": ratio,
        "overnightRatio": overnight_ratio,
        "coffeeG": coffee,
        "waterMl": ml,
        "temp": (args.temp or "").strip() or computed_temp(roast, process),
        "dial": int(args.dial) if args.dial is not None else computed_dial(roast, process),
        "time": (args.time or "").strip(),
        "goalTime": (args.goal_time or "").strip(),
        "rating": (args.rating or "딱 좋음").strip(),
        "memo": (args.memo or "").strip(),
    }
    if bean_id == "custom":
        log["combo"] = bean_name
    logs = list(doc["data"].get("brewLogs") or [])
    if any(l.get("id") == log["id"] for l in logs):
        raise UserError(f"같은 id 기록이 이미 있어: {log['id']}")
    logs.insert(0, log)
    print(f"계획   기록 추가 [{log['id']}] {date} · {bean_name} · {mode} {log['methodLabel']} · 1:{ratio} · {coffee}g → {ml}ml · {log['rating']}")
    if args.dry_run:
        out_json(log)
        return 0
    save_and_verify(doc, {"brewLogs": logs}, f"기록 추가 {bean_name}")
    if args.json:
        out_json(log)
    return 0


def cmd_remove_log(args) -> int:
    doc = load_doc(required=True)
    logs = [dict(l) for l in (doc["data"].get("brewLogs") or [])]
    log, _ = find_one(logs, args.match, "추출 기록")
    print(f"계획   기록 삭제 [{log.get('id')}] {log.get('date')} · {log.get('bean')} · {log.get('memo', '')[:40]}")
    if args.dry_run:
        out_json(log)
        return 0
    rest = [l for l in logs if l is not log]
    save_and_verify(doc, {"brewLogs": rest}, f"기록 삭제 {log.get('id')}")
    if args.json:
        out_json(log)
    return 0


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="커피&와인 Firestore(coffee_wine/main) 빠른 반영 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--dry-run", action="store_true", help="조회·계획만 출력하고 쓰지 않음")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="조회·계획만 출력하고 쓰지 않음")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("list", help="원두·추출 기록·와인 메모 현황", parents=[common])
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("seed", help="문서가 없으면 초기 시드 생성 (--force 는 시드로 덮어쓰기)", parents=[common])
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_seed)

    sp = sub.add_parser("add-bean", help="원두 추가", parents=[common])
    sp.add_argument("--name", required=True)
    sp.add_argument("--roaster", default="")
    sp.add_argument("--roast", required=True)
    sp.add_argument("--process", required=True)
    sp.add_argument("--note", default="")
    sp.add_argument("--id", default=None)
    sp.add_argument("--replace", action="store_true", help="같은 id/이름 원두가 있으면 덮어쓰기")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_add_bean)

    sp = sub.add_parser("update-bean", help="원두 필드 수정", parents=[common])
    sp.add_argument("--match", required=True, help="원두 id 또는 이름 일부")
    sp.add_argument("--name")
    sp.add_argument("--roaster")
    sp.add_argument("--roast")
    sp.add_argument("--process")
    sp.add_argument("--note")
    sp.add_argument("--active")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_update_bean)

    sp = sub.add_parser("remove-bean", help="원두 삭제", parents=[common])
    sp.add_argument("--match", required=True, help="원두 id 또는 이름 일부")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_remove_bean)

    sp = sub.add_parser("add-log", help="추출 기록 1건 추가", parents=[common])
    sp.add_argument("--bean", default="", help="원두 id 또는 이름 일부 (없으면 직접 조합)")
    sp.add_argument("--roast", default=None)
    sp.add_argument("--process", default=None)
    sp.add_argument("--mode", default="hot")
    sp.add_argument("--method", default="basic")
    sp.add_argument("--ratio", type=int, default=15)
    sp.add_argument("--overnight-ratio", dest="overnight_ratio", type=int, default=None)
    sp.add_argument("--ml", type=int, default=300)
    sp.add_argument("--coffee", type=float, default=None, help="원두 g (생략하면 ml/ratio 로 계산)")
    sp.add_argument("--temp", default="")
    sp.add_argument("--dial", type=int, default=None)
    sp.add_argument("--time", default="")
    sp.add_argument("--goal-time", dest="goal_time", default="")
    sp.add_argument("--rating", default="딱 좋음")
    sp.add_argument("--memo", default="")
    sp.add_argument("--date", default="")
    sp.add_argument("--id", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_add_log)

    sp = sub.add_parser("remove-log", help="추출 기록 삭제", parents=[common])
    sp.add_argument("--match", required=True, help="기록 id 또는 날짜·원두·메모 일부")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_remove_log)

    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except UserError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"실패: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
