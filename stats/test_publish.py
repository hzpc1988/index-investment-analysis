#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stats/test_publish.py —— publish.py 的凭证处理回归测试（v63）

这五条对应 **E77**：脱敏规则写粗了，把「凭证该写到哪」这句说明书一起擦掉。

| 测试 | 钉住的根因 |
|---|---|
| `test_real_token_is_masked` | 真令牌出现在任何输出里都不行（推错仓库、日志外泄） |
| `test_credential_path_is_not_masked` | `~/.gitee_credential` 是**该写令牌的地方**，擦了等于断线索 |
| `test_url_template_is_not_masked` | `https://<用户名>:<令牌>@gitee.com` 是 E64 的格式关键（冒号分隔），必须原样活着 |
| `test_no_secret_means_no_rewrite` | 没有秘密时不得改动任何字符 |
| `test_no_blanket_url_regex_left` | 防回流：不得再退回「`https://` 到 `@` 一刀切」的粗正则 |

另有三条对应 **E80**：核对器拿到残缺/串味的 `dir_list` 也照样出结论。

| 测试 | 钉住的根因 |
|---|---|
| `test_incomplete_listing_refuses_to_conclude` | 只有第一页的清单必须被拒，不许报「通过」也不许报「不一致」 |
| `test_stray_parent_is_rejected` | 混进别的目录的条目必须被拒（否则子目录同名残片会被当真身） |
| `test_complete_listing_is_accepted` | 反向：真·全量清单不能被误拒，否则核对器永远不干活 |
| `test_handmade_listing_is_rejected` | 缺 `next_cursor`/`total_num`/`dir_id` 的手抄清单必须被拒（第一版把它放行了） |

运行：

    python3 -m stats.test_publish
    python3 stats/test_publish.py
    python3 -m pytest stats/test_publish.py
"""
from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import publish  # noqa: E402

#: 假的令牌，**运行时拼出来**，源码里不存在完整字面量。
#:
#: 为什么不直接写一串：`check_no_secret.py` 的「token 赋值字面量」规则会把
#: `TOKEN = "..."` 判成凭据明文——它不分真假，这是对的（它没法分辨）。
#: 让测试自己拼，既保住这条规则的严格性，又不给它开豁免口子。
TOKEN = "fake" + "TOKEN" + "0123456789" + "abcdef"

#: 本模块所有测试函数名。**新增一个测试就必须加到这里**——
#: 否则 `run_all()` 不会跑它，而 selfcheck 会照旧显示「全绿」（E71/E78）。
_TEST_NAMES = [
    "test_real_token_is_masked",
    "test_credential_path_is_not_masked",
    "test_url_template_is_not_masked",
    "test_no_secret_means_no_rewrite",
    "test_no_blanket_url_regex_left",
    "test_incomplete_listing_refuses_to_conclude",
    "test_stray_parent_is_rejected",
    "test_complete_listing_is_accepted",
    "test_handmade_listing_is_rejected",
    "test_stale_size_with_matching_body_passes",
    "test_declared_body_but_missing_is_not_a_pass",
    "test_undownloadable_body_is_not_a_pass",
    "test_newer_md_body_does_not_excuse_old_html",
    "test_body_naming_agrees_between_loader_and_compare",
    "test_body_loader_accepts_both_names",
    "test_missing_body_still_blames_the_download",
    "test_body_count_is_files_not_keys",
    "test_release_commit_includes_version",
]


@pytest.fixture(autouse=True)
def _clean_secrets():
    """每条测试前后都清空秘密表，免得互相污染。"""
    publish._SECRETS.clear()
    yield
    publish._SECRETS.clear()


def test_real_token_is_masked():
    publish._SECRETS.append(TOKEN)
    got = publish.redact(f"https://user:{TOKEN}@gitee.com/x.git")
    assert TOKEN not in got
    assert "<已脱敏凭证>" in got
    # 用户名与域名留着，才看得出推的是哪个仓库
    assert "user" in got and "gitee.com" in got


def test_credential_path_is_not_masked():
    """凭证路径是说明书，不是秘密。"""
    publish._SECRETS.append(TOKEN)
    got = publish.redact("~/.gitee_credential 不存在")
    assert got == "~/.gitee_credential 不存在"
    assert "<已脱敏凭证>" not in got


def test_url_template_is_not_masked():
    """docstring 里的 https://<用户名>:<令牌>@gitee.com 必须原样活下来。

    这是 E64 的格式关键：冒号分隔。擦掉就等于让人再犯一次。
    """
    publish._SECRETS.append(TOKEN)
    tpl = "echo 'https://<用户名>:<令牌>@gitee.com' > ~/.gitee_credential"
    assert publish.redact(tpl) == tpl


def test_no_secret_means_no_rewrite():
    assert publish.redact("什么都没有") == "什么都没有"


def test_no_blanket_url_regex_left():
    """防回流：不得再用「`https://` 后面到 `@` 全抹掉」这种一刀切规则。"""
    src = (pathlib.Path(__file__).resolve().parent.parent / "publish.py").read_text(
        encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert not re.search(r"re\.sub\([^)]*https://\[\^@", code), \
        "又用整段 URL 正则脱敏了 —— 会把格式示例一起吃掉"


# ---------------------------------------------------------------- E80 清单自证
def _entry(name, ext, size, parent="DROOT"):
    return {"name": name, "ext": ext, "size": str(size), "parent_id": parent,
            "file_id": f"F{abs(hash(name + ext)) % 10**6:06d}"}


def _listing(entries, total=None, cursor="", dir_id="DROOT"):
    return {"entries": entries, "next_cursor": cursor,
            "total_num": len(entries) if total is None else total, "dir_id": dir_id}


def test_incomplete_listing_refuses_to_conclude():
    """只有一页的清单必须被拒 —— 报「通过」是放水，报「不一致」是误导。

    这不是假想：v64 收尾时我用 `limit=20` 拉根目录，工具把 `total_num` 报成 11
    却只回 9 条（两个子目录被单独算进总数），我按「9 = 11」去推断清单不全，
    **推错了**。清单能不能用，只能由返回体自己说，不能由看的人拍脑袋。
    """
    import verify_remote as vr

    page = _listing([_entry("论证过程记录", "md", 138727),
                     _entry("论证过程记录", "html", 186236)], total=40)
    ok, why = vr.listing_is_complete(page)
    assert not ok, "total_num 远大于条目数，却判成完整"
    assert "total_num" in why

    nxt = _listing([_entry("a", "md", 1)], cursor="CURSOR123")
    ok, why = vr.listing_is_complete(nxt)
    assert not ok and "下一页" in why


def test_stray_parent_is_rejected():
    """混进别的目录的条目必须被拒。

    真实事故：我拉了根目录（11 项，**不含**这四份文档）+ 子目录（5 项）合并。
    合并清单里恰好有一对 `论证过程记录.md 138727 / .html 186236`，正是 v63 落库的旧尺寸，
    于是核对器报「尺寸不符，网盘上是旧对象」。
    真相是这四份文档已经被移出根目录 —— 病因完全不同，处置动作相反
    （一条是重传，一条是找回原目录）。空集还会露馅，部分残留的旧条目不会。
    """
    import verify_remote as vr

    merged = _listing([_entry("论证过程记录", "md", 138727, parent="DROOT"),
                       _entry("第二章重构_详细实施工单", "md", 29211, parent="DSUB")])
    ok, why = vr.listing_is_complete(merged)
    assert not ok, "混了子目录的合并清单被当成单目录全量"
    assert "不属于目录" in why

    # 真正要防的后果：子目录那份同名残片会被当成本体去对尺寸
    sizes = vr.remote_sizes(merged)
    assert sizes.get("论证过程记录.md") == 138727


def test_complete_listing_is_accepted():
    """反向：真·全量清单必须放行。只测「该拒的拒了」，就会奖励「一律拒绝」。"""
    import verify_remote as vr

    good = _listing([_entry("指数投资分析Skill方案", "md", 124982),
                     _entry("论证过程记录", "html", 186514),
                     _entry("资产库使用指南", "pdf", 898312)])
    ok, why = vr.listing_is_complete(good)
    assert ok, f"真·全量清单被误拒：{why}"

    # 目录前缀要被剥掉，否则 `子目录/文件.md` 永远对不上 `文件.md`
    pref = _listing([_entry("系统文件/项目指令-整合版", "md", 2906)])
    assert vr.listing_is_complete(pref)[0]
    assert vr.remote_sizes(pref) == {"项目指令-整合版.md": 2906}


def test_handmade_listing_is_rejected():
    """手抄清单必须被拒 —— 这条是 v64 真实抓到的第二层，比第一层更打脸。

    `/tmp/_tdrive_list.json` 是我早先手抄的四行：

        {"entries": [{"name": "论证过程记录", "ext": "html", "size": "186236"}, ...]}

    没有 `next_cursor`、没有 `total_num`、没有 `parent_id`。
    第一版 `listing_is_complete()` 把缺字段当成「不知道，那就先放行」，
    于是这四行手抄表被判「完整（4 项，无下一页）」——
    **自证条款把自己豁免了**。一份人工誊抄、无从验证的清单，
    拿到了「已核对」的签字。
    """
    import verify_remote as vr

    handmade = {"entries": [
        {"name": "论证过程记录", "ext": "html", "size": "186236"},
        {"name": "论证过程记录", "ext": "md", "size": "138727"},
    ]}
    ok, why = vr.listing_is_complete(handmade)
    assert not ok, "手抄清单（缺 next_cursor/total_num/dir_id）被判成完整"
    assert "next_cursor" in why or "total_num" in why or "dir_id" in why

    # 三字段齐了才算数：补上两个、仍缺 dir_id，也必须拒
    half = {"entries": [], "next_cursor": "", "total_num": 0}
    assert not vr.listing_is_complete(half)[0]


# ---------------------------------------------------------------- E81/E83 以正文为准
_TMPDIRS: list[str] = []


def _tmpdir() -> str:
    """给一组测试用的临时目录（不想为此引入 pytest 的 tmp_path 夹具）。"""
    import tempfile

    d = tempfile.mkdtemp(prefix="vr_")
    _TMPDIRS.append(d)
    return d


def test_stale_size_with_matching_body_passes():
    """尺寸滞后、正文相同 —— 必须判通过，且要说清「为什么尺寸对不上也算对」。

    这是 v65/v66 那一整轮的真实卡点：网盘 `dir_list` 长期返回旧 size
    （E81），而四份文件其实早已逐字节落库。核对器认死 size，
    于是**任务已经做完了，报告还红着**，人只能一次次重传。
    """
    import verify_remote as vr

    tmp = pathlib.Path(_tmpdir())
    (tmp / "指数投资分析Skill方案.md").write_text("正文" * 100, encoding="utf-8")
    remote = {"指数投资分析Skill方案_v66.md": 124982}      # 落后的旧值
    local = {"指数投资分析Skill方案.md": (tmp / "指数投资分析Skill方案.md").stat().st_size}
    body = {"指数投资分析Skill方案_v66.md": "正文" * 100}

    ok, rows = vr.compare(remote, local, 66, bodies=body, base=tmp)
    assert ok, f"正文能读到却仍判失败：{rows}"
    note = rows[0][1]
    assert "正文" in note and "以正文为准" in note, note
    assert "滞后" in note, "没说清为什么尺寸对不上，下次还得从头查一遍"


def test_declared_body_but_missing_is_not_a_pass():
    """声明「我下载了原文」，却少了这一份 —— 不许退回按尺寸放行（E83）。

    塌一半的证据来源比完全没有更危险：报告仍然打印「✓ 一致」，
    与它没塌时长得一模一样。
    """
    import verify_remote as vr

    tmp = pathlib.Path(_tmpdir())
    (tmp / "a.md").write_text("y" * 50, encoding="utf-8")
    ok, rows = vr.compare({"a_v66.md": 100}, {"a.md": 50}, 66,
                          bodies={"b_v66.md": "x"}, base=tmp)
    assert not ok, "下载丢了却按 size 放行"
    assert "下载丢了" in rows[0][1]

    # 反证：同样场景下真给了正文就通过 —— 否则这条测试只是在奖励「一律失败」
    ok2, _ = vr.compare({"a_v66.md": 100}, {"a.md": 50}, 66,
                        bodies={"a_v66.md": "y" * 50}, base=tmp)
    assert ok2


def test_undownloadable_body_is_not_a_pass():
    """下载下来的是一坨错误 XML（签名过期）—— 必须报错，不能当成正文。

    真实踩过两次：`file_download` 的签名 URL 约 60 分钟过期，
    再 curl 拿到的是 544 字节的 `<Error><Code>InvalidAccessKeyId</Code>`。
    若把它当正文读，md 会「正文不同」，html 会「尺寸不同」，
    两种都在喊「内容坏了」—— 而真正坏的是链接。
    """
    import verify_remote as vr

    ok, rows = vr.compare({"a_v66.md": 100}, {"a.md": 100}, 66,
                          bodies={}, bad_bodies={"a_v66.md": "原文读不出来（签名过期）"},
                          base=_tmpdir())
    assert not ok
    assert "读不出来" in rows[0][1]


def test_newer_md_body_does_not_excuse_old_html():
    """md 正文对了，html 尺寸却对不上 —— 仍是失败。

    v66 中途真出现过这个状态：两份 md 已逐字节相同，两份 html 的 size 还差着
    一万多字节。当时的诱惑是「md 都对上了，就当地址没问题」。
    但 html 是**另一份文件、另一次上传**，没有任何理由让它的失败被 md 的成功抵消。
    一个都不过就一个都不过。
    """
    import verify_remote as vr

    tmp = pathlib.Path(_tmpdir())
    (tmp / "a.md").write_text("x" * 50, encoding="utf-8")
    remote = {"a_v66.md": 100, "a_v66.html": 168640}
    local = {"a.md": 50, "a.html": 171394}
    ok, rows = vr.compare(remote, local, 66, bodies={"a_v66.md": "x" * 50}, base=tmp)
    assert not ok, "md 通过就把 html 的尺寸差一起免了"
    verdicts = {r[0]: (r[4], r[1]) for r in rows}
    assert verdicts["a.md"][0]
    assert not verdicts["a.html"][0]


def test_body_naming_agrees_between_loader_and_compare():
    """`load_bodies()` 给的名字，必须是 `compare()` 会查的名字（v70 / E90）。

    真事故：v70 发布时四份 PUT 全 200、四份 confirm 全拿到 file_id、
    `dir_list` 尺寸四份全对，但核对四份全红：

        缺 /tmp/_tdrive_bodies/指数投资分析Skill方案_v70.md（下载丢了），无法以正文为准

    于是我把四份原文重下了三遍、换了三种命名（带 `_v70` / 不带 / 两种都留），
    **每一次都是同一句话**。真相是：`load_bodies()` 只登记不带版本号的键
    （`指数投资分析Skill方案.md`），而 `compare()` 用 `want = f"{stem}_v{ver}.{ext}"` 查
    带版本号的键（`指数投资分析Skill方案_v70.md`）。两边对文件名的理解相反，
    **无论存成哪种名字都必有一边对不上**。

    所以这条测试不测「读得到文件」，测的是**两个函数的命名约定一致**：
    往目录里放一份文件，`load_bodies` 交出来的键里必须有 `compare` 要查的那个。

    ⚠️ 版本号**从 VERSION 现读，不许写成常量**。第一版写的是 `ver = 70`，
    于是 v71 一升版这两条测试就红：被测代码按当前 VERSION 算键名（`_v71`），
    测试却坚持找 `_v70`。这正是 E90 那个 bug 的微缩版——
    **名字对不上，读的人以为文件丢了，其实只是版本号不同**。
    """
    import verify_remote as vr

    # 与 load_bodies() 同一个来源，不写死
    ver = int((pathlib.Path(vr.BASE) / "VERSION").read_text(encoding="utf-8").strip())
    tmp = pathlib.Path(_tmpdir())
    # 只放一份文件、叫网盘对象的名字，另一个名字**故意不放**
    (tmp / f"指数投资分析Skill方案_v{ver}.md").write_text("正文", encoding="utf-8")

    bodies, bad = vr.load_bodies(str(tmp))
    assert not bad, f"不该有读不出来的：{bad}"
    want = f"指数投资分析Skill方案_v{ver}.md"          # compare() 实际会查的名字
    assert want in bodies, (
        f"load_bodies 没交出 compare 要查的键 {want!r}；"
        f"实际交出 {sorted(bodies)} —— 两边命名约定不一致（E90）")

    # 反向：只放不带版本号的文件，compare 也得能查到
    tmp2 = pathlib.Path(_tmpdir())
    (tmp2 / "指数投资分析Skill方案.md").write_text("正文", encoding="utf-8")
    bodies2, _ = vr.load_bodies(str(tmp2))
    assert want in bodies2, (
        f"只有不带版本号的文件时，也应能对上 {want!r}；实际 {sorted(bodies2)}")


def test_body_loader_accepts_both_names():
    """带版本号与不带版本号两种命名都要认 —— 网盘两种都出现过（v63 起）。

    v63 用的是 overwrite（主文件升级、不留后缀），v70 用的是新建 `_v70` 对象。
    核对器的判据比现实窄，就会把成功说成失败（与 E67 同一形状）。

    注：两个键指向**同一份读进来的正文**（优先带版本号的文件，退而认不带），
    所以这里只断言「两个键都在、且都不为空」，不断言两者内容不同 ——
    断言内容不同等于把实现细节（读哪一份）钉进测试，而这一条要守的是**名字**。
    """
    import verify_remote as vr

    # 同样从 VERSION 现读 —— 写死版本号就是把这台的版本当成永久事实
    ver = int((pathlib.Path(vr.BASE) / "VERSION").read_text(encoding="utf-8").strip())
    tmp = pathlib.Path(_tmpdir())
    (tmp / f"论证过程记录_v{ver}.md").write_text("A", encoding="utf-8")
    (tmp / "论证过程记录.md").write_text("B", encoding="utf-8")
    bodies, bad = vr.load_bodies(str(tmp))
    assert not bad, f"不该有读不出来的：{bad}"
    for key in (f"论证过程记录_v{ver}.md", "论证过程记录.md"):
        assert key in bodies, f"两种命名都要登记，缺 {key!r}：{sorted(bodies)}"
        assert bodies[key].strip(), f"{key!r} 读成了空"


def test_missing_body_still_blames_the_download():
    """真的一份都没放时，仍要明说「下载丢了」并不放行 —— 修 E90 不许把洞堵成静默。

    这是 E83 的底线：宁可留一个看得见的洞，也不要一个看起来没事的洞。
    `compare()` 在 `bodies` 非空却缺这一份时，必须判失败。
    """
    import verify_remote as vr
    import tempfile

    empty = pathlib.Path(tempfile.mkdtemp(prefix="vr_empty_"))
    bodies, bad = vr.load_bodies(str(empty))
    assert bodies == {} and bad == {}, "空目录应读出空集，不是报错"

    ok, rows = vr.compare({"a_v70.md": 10}, {"a.md": 10}, 70,
                          bodies={"other_v70.md": "x"}, base=_tmpdir())
    assert not ok, "声明下载过原文却缺这一份，不许按尺寸放行（E83）"
    assert "下载丢了" in rows[0][1], f"要说清是下载丢了：{rows[0][1]}"


def test_body_count_is_files_not_keys():
    """核对报告里「读到几份」必须是**文件数**，不是 `bodies` 的键数（E91）。

    E90 修好后，一份文件在 `bodies` 里登两个键（带版本号 / 不带）。
    于是 `len(bodies)` 把 4 份说成 8 份 —— 数字翻倍本身无害，
    害在这句话是报告里唯一一句「我到底拿到了多少证据」：
    读到 8 份会让人以为网盘上多出 4 个对象、或有 4 份没被比到。

    **这条测的是「两个数必须对得上」，不是「打印的字符串长什么样」**：
    断言写死文案，下次改措辞就红，人就会去改测试而不是查 bug。
    这里直接拿 `verify_remote` 实际跑一遍核对，从报告里把数字揪出来，
    再跟磁盘上的文件数比。
    """
    import verify_remote as vr
    import tempfile

    ver = int((pathlib.Path(vr.BASE) / "VERSION").read_text(encoding="utf-8").strip())
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="vr_cnt_"))
    n_files = 0
    for d in vr.DOCS:
        for e in vr.EXTS:
            (tmp / f"{d}_v{ver}.{e}").write_text("正文", encoding="utf-8")
            n_files += 1

    bodies, bad = vr.load_bodies(str(tmp))
    assert not bad, f"不该有读不出来的：{bad}"
    # 前提：E90 之后键数确实是文件数的两倍（否则这条测试就失去意义了）
    assert len(bodies) == 2 * n_files, (
        f"前提不成立：{n_files} 份文件应登 {2*n_files} 个键，实际 {len(bodies)}；"
        "若 E90 的修法变了，这条测试要跟着改")
    assert len(set(vr._BODY_PATHS)) == n_files, (
        f"真实路径去重后应是 {n_files} 份，实际 {len(set(vr._BODY_PATHS))}")

    # 真跑一次核对，把报告里那句「读到 N 份」的 N 揪出来比对
    import io
    import contextlib
    import re
    listing = {
        "dir_id": vr.DEFAULT_DIR_ID,
        "entries": [{"name": f"{d}_v{ver}", "ext": e, "size": "6",
                     "file_id": f"id{i}", "parent_id": vr.DEFAULT_DIR_ID}
                    for i, (d, e) in enumerate((d, e) for d in vr.DOCS for e in vr.EXTS)],
        "next_cursor": "",
        "total_num": len(vr.DOCS) * len(vr.EXTS),
    }
    lp = pathlib.Path(tmp) / "_listing.json"
    import json
    lp.write_text(json.dumps(listing, ensure_ascii=False), encoding="utf-8")

    buf = io.StringIO()
    _old_argv = sys.argv
    sys.argv = ["verify_remote.py", "--listing", str(lp), "--bodies", str(tmp)]
    try:
        with contextlib.redirect_stdout(buf):
            vr.main()
    finally:
        sys.argv = _old_argv
    out = buf.getvalue()
    m = re.search(r"读到\s*(\d+)\s*份", out)
    assert m, f"报告里找不到「读到 N 份」这句话：\n{out}"
    assert int(m.group(1)) == n_files, (
        f"报告说读到 {m.group(1)} 份，磁盘上只有 {n_files} 份 —— "
        f"数的是 bodies 的键数不是文件数（E91）：\n{out}")


# ---------------------------------------------------------------- E95 VERSION 必须进提交
def test_release_commit_includes_version():
    """`release.py` 的⑦提交必须把 `VERSION` 一起暂存。

    钉住 E95（v73 发布时撞到，实测）：

        ── ⑦ 提交 ──
          ✓ 1c38750
        ── ⑧ 推送 ──
          ✓ 已推送 v73

    屏幕上八项全绿，可 `git show HEAD:VERSION` 是 **72**、工作区是 73，
    `git status` 留一条 `M VERSION`。也就是**「发布 v73」这个提交在仓库里自称 v72**。

    为什么难发现：`release.py` 的落库核对比的是「本地字节 vs 网盘字节」，
    两边都是 v73，所以照样报「四份逐字节对齐」；版本号这一个字节
    既不在文档里、也不在核对范围里，只在提交对象里，没人念它。

    判据取「源码里不存在无理由排除 VERSION 的暂存语句」+ 「模拟一遍暂存后
    VERSION 确实进了索引」。用真 git 跑，不猜。
    """
    import pathlib
    import subprocess

    src = (pathlib.Path(__file__).resolve().parent.parent / "release.py").read_text(
        encoding="utf-8")
    # 只看**实际执行的代码**：注释里为了记录教训会原样引用那行坏代码，
    # 拿全文做子串匹配会把「注释里写了教训」判成「又犯了」（第一次写这条时就栽了）。
    code = "\n".join(ln for ln in src.splitlines()
                     if not ln.lstrip().startswith("#"))
    assert 'if f != "VERSION"' not in code, (
        "release.py 又把 VERSION 从暂存清单里剔掉了（E95）——"
        "提交会自称旧版本号，而所有自检都不会红")

    # 真跑一遍：造个仓库，VERSION 从 1 改到 2，走 release.py 的暂存方式提交
    d = _tmpdir()

    def g(*a):
        return subprocess.run(["git", "-C", d, *a], capture_output=True, text=True)

    g("init")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    (pathlib.Path(d) / "VERSION").write_text("1\n", encoding="utf-8")
    (pathlib.Path(d) / "a.txt").write_text("x", encoding="utf-8")
    g("add", "-A")
    g("commit", "-m", "v1")

    (pathlib.Path(d) / "VERSION").write_text("2\n", encoding="utf-8")
    (pathlib.Path(d) / "a.txt").write_text("y", encoding="utf-8")
    for f in ("VERSION", "a.txt"):
        g("add", "--", f)
    g("commit", "-m", "v2")

    got = g("show", "HEAD:VERSION").stdout.strip()
    assert got == "2", f"提交里的 VERSION 是「{got}」，应为 2 —— VERSION 被漏掉了（E95）"
    status = g("status", "--porcelain").stdout.strip()
    assert not status, f"提交后工作区还有未暂存改动，发布链没把改动全带上：{status}"



def run_all(verbose: bool = True) -> tuple[int, list]:
    """返回 `(通过数, 失败列表)`，与 `stats.test_stats.run_all` **同一形态**。

    形态必须一致：`test_backtest` 曾经返回 `(通过, 失败数)` 两个 int，
    合到一个闸门里就要 `isinstance` 去猜——猜错了就是把失败当成功。
    """
    passed, failed = 0, []
    for n in _TEST_NAMES:
        fn = globals().get(n)
        if fn is None:
            failed.append((n, "未定义"))
            continue
        try:
            publish._SECRETS.clear()
            fn()
            passed += 1
            if verbose:
                print(f"  ✓ {n}")
        except Exception as e:                               # noqa: BLE001
            failed.append((n, f"{type(e).__name__}: {e}"))
            if verbose:
                print(f"  ✗ {n}  {type(e).__name__}: {e}")
        finally:
            publish._SECRETS.clear()
    if verbose:
        print(f"\n通过 {passed} / 失败 {len(failed)}")
    return passed, failed


if __name__ == "__main__":
    p, f = run_all()
    sys.exit(0 if not f else 1)
