# -*- coding: utf-8 -*-
"""逻辑指纹：视觉字符串变化不应使数据缓存失效。"""
from logic_hash import logic_hash_text


def test_visual_string_does_not_change_hash():
    base = 'def f():\n    return 1\nCSS = "<div class=\\"a\\">文字</div>"\n'
    visual = base.replace('class="a"', 'class="b"')
    assert logic_hash_text(base) == logic_hash_text(visual)


def test_numeric_rule_changes_hash():
    base = "def f():\n    return 1\n"
    changed = "def f():\n    return 2\n"
    assert logic_hash_text(base) != logic_hash_text(changed)
