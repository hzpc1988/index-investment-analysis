#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 `file_upload` 的返回生成票据文件，供 `sync.py` 直接 PUT（v59）。

用法（把网盘工具返回的原始 JSON 从 stdin 喂进来）：

    echo '<json>' | python3 mk_ticket.py <文档> <扩展名>

或者一次给四份（每份一行 JSON，按 方案md / 方案html / 记录md / 记录html 顺序）：

    python3 mk_ticket.py --batch < payloads.txt

**它解决的到底是什么问题**：v59 之前，发布链路里有一环必须靠人手工完成——
在网盘工具里逐个调 `file_upload`，把返回的 JSON 抄出来，再用
`_ticket_save.py` 落盘。这一环断在任何一次「忘了抄」「抄错大小」上，
而 `release.py` 自己起不来（它只会检查票据在不在，不会自己申请）。

`file_upload` 是非签名接口，返回里含 **临时上传 URL 的签名**（一次性、约 2 小时）。
那份签名在 `path`/`headers` 里，**必须原样落进票据**，少一个头就是
`SignatureDoesNotMatch`。

目录 ID 从 `.tdrive.json` 读——这是唯一真源（v58 那次从 COS path 反解，
拿到的是对象存储键，dir_list 直接回 11510 not exist fileID）。
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import urllib.parse

BASE = pathlib.Path(__file__).resolve().parent
TICKET_DIR = pathlib.Path("/tmp")

#: 文档名 → 本地文件名（与 sync.py 的 DOCS 一致）
DOCS = {
    "指数投资分析Skill方案": {"md": "指数投资分析Skill方案.md", "html": "指数投资分析Skill方案.html"},
    "论证过程记录": {"md": "论证过程记录.md", "html": "论证过程记录.html"},
}


def read_dir_id() -> str:
    """从 `.tdrive.json` 取目录 ID。取不到就明确报错，不猜。"""
    p = BASE / ".tdrive.json"
    if not p.is_file():
        raise SystemExit(
            "❌ 缺 .tdrive.json。目录 ID 无处可查时**不要猜**——\n"
            "   v58 那次从 COS path 反解出的 AAAAAAA… 是对象存储键，不是目录 ID。\n"
            "   正确做法：dir_list(父目录) 找到目标文件夹的 file_id，写进 .tdrive.json。")
    d = json.loads(p.read_text(encoding="utf-8"))
    did = d.get("dir_id")
    if not did:
        raise SystemExit("❌ .tdrive.json 里 dir_id 为空。先按其中的说明补齐，再来。")
    return did


def _extract(raw: str) -> dict:
    """从工具返回里抠出那个带 path/headers/confirm_key/task_id 的 JSON。

    容忍三种形状：裸对象、`{"result": {...}}` 包一层、前后有日志行。
    判据是「有没有 path 与 headers」，而不是「像不像 JSON」——
    形似而内容不对的 JSON 比没有更麻烦。
    """
    start = raw.find("{")
    while start >= 0:
        end = raw.rfind("}")
        while end > start:
            try:
                obj = json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                end = raw.rfind("}", start, end)
                continue
            if isinstance(obj, dict):
                if "path" in obj and "headers" in obj:
                    return obj
                for v in obj.values():
                    if isinstance(v, dict) and "path" in v and "headers" in v:
                        return v
            break
        nxt = raw.find("{", start + 1)
        start = nxt
    raise SystemExit("❌ 给的 JSON 里没有 path + headers，不是 file_upload 的返回。")


def _missing(obj: dict) -> list[str]:
    need = ("domain", "path", "headers", "confirm_key", "task_id")
    return [k for k in need if k not in obj]


#: 签名必须原样带上的头。名单是**签名自己声明的**，不能靠人工记。
#: `x-cos-security-token` 特例：它**不在** q-header-list 里（不参与签名），
#: 但临时密钥必须带 —— 少它就是 403 InvalidAccessKeyId，
#: 而且报文写着 "Access Key Id does not exist"，读起来像 AK 填错，
#: 极易误导人到「AK 是不是过期了」上去查半天。E88。
ST_TAG = "x-cos-security-token"


def heal_headers(payload: dict, raw_line: str = "") -> dict:
    """把一份 file_upload 返回的头补全，缺 x-cos-security-token 就明确报错。

    v68 新增，起因 E88：一次性把四份 json 用 heredoc 喂给 `--batch`，
    命令行里四个 `"x-cos-security-token":"MRZRUHs7...GdSU6gKW0QIBBfDvXGz63a..."`
    只保留了公共前缀，尾部全被截断。四份票据**都**缺这个头，
    PUT 一律 403 InvalidAccessKeyId。症状与「密钥过期」完全一样。
    """
    headers = dict(payload.get("headers") or {})
    have = {k.lower() for k in headers}
    if ST_TAG in have:
        return headers
    # 从原始返回行里再捞一次：有时是上游 JSON 已丢，但原文还在
    m = re.search(r'"x-cos-security-token"\s*:\s*"([^"]+)"', raw_line or "")
    if m:
        headers[ST_TAG] = m.group(1)
        print(f"  ⚠️  {ST_TAG} 未随 JSON 到达，已从原文补回（{len(m.group(1))} 字符）")
        return headers
    raise SystemExit(
        "❌ 返回里没有 x-cos-security-token——PUT 必 403 InvalidAccessKeyId。\n"
        "   这不是密钥过期，是**这个头丢了**。查两点：\n"
        "   ① 你是不是手抄/heredoc 粘贴时把它截断了（v68 就是这么丢的）；\n"
        "   ② 签名原样落盘最好直接从工具返回体 `json.dump`，不要过人手。")


def write_ticket(doc: str, ext: str, payload: dict, raw_line: str = "") -> pathlib.Path:
    """把一份 file_upload 返回落成 sync.py 能吃的票据。"""
    local = BASE / DOCS[doc][ext]
    if not local.is_file():
        raise SystemExit(f"❌ 本地文件不存在：{local}（先 build_html.py）")
    miss = _missing(payload)
    if miss:
        raise SystemExit(f"❌ {doc}.{ext} 的返回缺字段 {miss}，不能生成票据")
    payload = dict(payload)
    payload["headers"] = heal_headers(payload, raw_line)

    ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    size = local.stat().st_size
    # 远端对象名以**实际申请上传时用的名字**为准，缺省才退回标准名（v71）。
    #
    # 为什么要这个字段：v71 遇到 E92（file_id 与 COS 键稳定错配），
    # 修法是以 `_v71r` / `_v71f` 这类**新名字**重建对象绕开被污染的映射。
    # 但 `release.py` 的票据闸门原来只看 `file_name` 是不是 `_v71`，
    # 于是「实际落库叫 _v71f」被判成「票据与本次定稿不符」而停下 ——
    # 它拦的是一个真实风险（把 v38 的内容塞进叫 v39 的格子），
    # 但判据把「名字」当成「版本身份」的代理，代理在换名发布时失真。
    # 现在两件事分开记：`file_name` 供闸门认版本身份，`remote_name` 记真实对象名。
    #
    # ⚠️ 真实对象名**不能从 `path` 取**：`path` 里是 COS 键
    #    （`/smh2mf8nq7i9cemv/AAAAAAAA…md`），那是对象存储的内部键，
    #    不是 dir_list 里显示的名字。v71 第一版就是这么取的，票据里于是写着
    #    一长串 AAAAAAAA…；`release.py` 的闸门当然判它「不带 _v71」。
    #    正确来源有三个，按可靠性排序：
    #      ① 调用方显式给 `remote_name`（`file_upload` 时用的文件名，最可靠）；
    #      ② `preview_url` / `download_url` 里 `filename*=UTF-8''…`（URL 编码的原名）；
    #      ③ 退回标准名 `{doc}_v{ver}.{ext}` —— 明确是**猜的**，只在不换名时成立。
    remote = str(payload.get("remote_name") or "").strip()
    if not remote:
        blob = " ".join(str(payload.get(k) or "") for k in ("preview_url", "download_url", "url"))
        m = re.search(r"filename\*?=(?:UTF-8'')?([^&\"']+)", urllib.parse.unquote(blob))
        if m:
            remote = pathlib.Path(urllib.parse.unquote(m.group(1))).name
    if not remote:
        remote = f"{doc}_v{ver}.{ext}"
    ticket = {
        "domain": payload["domain"],
        "path": payload["path"],
        "headers": payload["headers"],
        # ⚠️ 用**本地真实字节数**，不用返回里可能的旧值：
        #    票据声明的大小与本地不符时，sync.py 会判「大小不符」并拒绝——
        #    那道检查是对的，所以这里必须先对。
        "expected_size": size,
        "file_name": f"{doc}_v{ver}.{ext}",
        "remote_name": remote,
        "confirm_key": payload["confirm_key"],
        "task_id": payload["task_id"],
    }
    out = TICKET_DIR / f"_tdrive_{doc}_{ext}.json"
    out.write_text(json.dumps(ticket, ensure_ascii=False), encoding="utf-8")
    tag = "" if remote == ticket["file_name"] else f"  → 远端名 {remote}"
    print(f"  ✓ {out.name}  {ticket['file_name']}  {size} 字节{tag}")
    return out


def main(argv: list[str]) -> int:
    did = read_dir_id()
    print(f"目录 ID：{did}（来自 .tdrive.json）")

    if argv[1:2] == ["--batch"]:
        lines = [ln.strip() for ln in sys.stdin.read().splitlines() if ln.strip()]
        order = [(d, e) for d in DOCS for e in ("md", "html")]
        if len(lines) != len(order):
            raise SystemExit(
                f"❌ --batch 需要 {len(order)} 行（每行一份 file_upload 返回），"
                f"实际 {len(lines)} 行。顺序：{order}")
        for (doc, ext), line in zip(order, lines):
            write_ticket(doc, ext, _extract(line), raw_line=line)
        print("四份票据就绪。下一步：python3 sync.py --already-uploaded 之后核对。")
        return 0

    if len(argv) != 3:
        print(__doc__)
        return 1
    doc, ext = argv[1], argv[2]
    if doc not in DOCS or ext not in ("md", "html"):
        raise SystemExit(f"❌ 不认识的文档/扩展名：{doc} / {ext}")
    raw = sys.stdin.read()
    write_ticket(doc, ext, _extract(raw), raw_line=raw)
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main(sys.argv))
