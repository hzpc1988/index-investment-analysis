"""订阅探活命令行：`python3 probe_subscription.py`

用途：每天跑一次，把「token 还能不能用」变成可累积的事实。
失效时给出的建议指向**续费**，而不是「再建一个 token」。

退出码约定（方便接定时任务）：
  0 = 今天可用
  1 = 今天不可用（已记入历史）
  2 = 本机连 token 都没有（环境和订阅都不是问题，是需要先贴一颗）
"""

from __future__ import annotations

import sys


def main() -> int:
    try:
        import token_pool
    except Exception as e:                                   # noqa: BLE001
        print(f"无法导入 token_pool：{e}")
        return 2

    cands = token_pool.candidates()
    if not cands:
        # 本机一颗都没有：先尝试从 gitee 拉回来（v73 的自动恢复）
        try:
            import gitee_vault
            ok, msg = gitee_vault.pull_into_shadow()
            print(f"自动恢复：{msg.splitlines()[0] if msg else ok}")
        except Exception as e:                               # noqa: BLE001
            print(f"自动恢复失败：{type(e).__name__}: {e}")
        cands = token_pool.candidates()
    if not cands:
        print("本机没有任何 token，也没有可恢复的镜像。")
        print("  去 https://www.lixinger.com/open/api 复制 token，然后：")
        print("  echo '<token>' >> ~/.lixinger_tokens && chmod 600 ~/.lixinger_tokens")
        return 2

    # 只用一颗代表账号状态：同一账号的多颗 token 共用一份订阅，
    # 探哪一颗结论都一样（这正是「再建一颗」没用的原因）。
    fp = token_pool.fingerprint(cands[0])

    import data_source
    import subscription_probe

    ds = data_source.DataSource()
    ok, msg = ds.health("000300")
    subscription_probe.record(ok, fp, msg)

    print(f"探活：{fp}… → {'可用' if ok else '不可用'}")
    print(f"  服务端说：{msg}")
    print(f"  {subscription_probe.summary_line(fp)}")

    v = subscription_probe.verdict(fp)
    if v["status"] != "healthy":
        print()
        print(f"该怎么办：{v['advice']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
