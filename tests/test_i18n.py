import glob
import json
import os
import re

import pytest

from p6mcp import config, i18n, policy, settings_logic

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def catalog(code):
    with open(os.path.join(i18n.LOCALE_DIR, f"{code}.json"), encoding="utf-8") as fh:
        legacy = {k: v for k, v in json.load(fh).items() if not k.startswith("_")}
    return dict(legacy, **i18n._workspace_strings(code))


def used_keys() -> set:
    keys = set()
    for path in glob.glob(os.path.join(ROOT, "p6mcp", "settings_app", "*.py")):
        src = open(path, encoding="utf-8").read()
        keys |= set(re.findall(r"""tr\(\s*["']([a-z_.0-9]+)["']""", src))
        keys |= set(re.findall(r"""["']((?:nav|db\.col|db\.kind|db\.r)\.[a-z_.0-9]+)["']""", src))
    keys |= {f"kind.{k}" for k in policy.KINDS} | {f"restart.{k}" for k in settings_logic.RESTART_KEYS}
    states = ("not_installed", "not_registered", "registered", "outdated", "error")
    keys |= {f"cl.state.{k}" for k in states} | {f"cl.detail.{k}" for k in states}
    from p6mcp import clients
    keys |= {a.note for a in clients.ADAPTERS if a.note}  # remarks of the Clients page (cl.note.<id>)
    return keys


def test_every_used_key_is_in_english():
    missing = {k for k in used_keys() if not k.endswith(".")} - set(catalog("en"))  # "kind." + ...: dynamic
    assert not missing, missing


@pytest.mark.parametrize("code", [c for c in i18n.available() if c != "en"])
def test_translations_are_complete_with_the_same_placeholders(code):
    en, other = catalog("en"), catalog(code)
    assert set(other) == set(en), set(en) ^ set(other)
    for k, v in en.items():
        assert set(re.findall(r"{(\w+)}", v)) == set(re.findall(r"{(\w+)}", other[k])), k


@pytest.mark.parametrize("code", ["en", "fr"])
def test_house_style(code):
    for k, v in catalog(code).items():
        assert not re.search("[–—«»“”]", v) and "--" not in v, k


def test_french_is_accented():
    fr = catalog("fr")
    assert fr["nav.database"] == "Base de données" and fr["db.state.failed"].startswith("Échec")


def test_chinese_skill_actions_use_skill_not_technique():
    zh = catalog("zh")
    assert zh["cl.skill.install"] == "安装技能"
    assert "技巧" not in " ".join(value for key, value in zh.items() if key.startswith("cl.skill."))


def test_chinese_instructions_keep_tool_names_and_cover_sources():
    from p6mcp import instructions

    text = instructions.build({"language": "zh"}, "zh")
    assert "单机版 SQLite" in text and "p6_project_summary" in text
    assert "dry_run=true" in text and "confirmation_token" in text
    assert "按 F9 排程" in text
    eppm = instructions.build({"data_source": "eppm", "language": "zh"}, "zh")
    assert "EPPM" in eppm and "p6_eppm_push" in eppm and "p6_eppm_schedule" in eppm
    assert "SQL Server 或 Oracle" in instructions.build({"data_source": "pmdb"}, "zh")


def test_chinese_remote_page_describes_the_nps_reverse_proxy():
    zh = catalog("zh")
    assert zh["remote.setup"] == "NPS / NPC 连接设置"
    assert zh["remote.nps.server"] == "NPS 服务器地址"
    assert "127.0.0.1:39217" in zh["remote.nps.proxy"].format(port=config.DEFAULTS["http_port"])
    assert "Authorization" in zh["remote.nps.proxy"] and "Bearer" in zh["remote.bearer.note"]
    assert zh["nav.server"] == "MCP 服务"
    assert "主机名一致" not in zh["remote.nps.proxy"]
    assert "Basic" in zh["remote.nps.public_note"]
    assert "反向代理" in zh["remote.nps.proxy"] and "npc.conf" in zh["remote.nps.note"]
    for lang in ("en", "fr", "zh"):
        text = "\n".join(catalog(lang).values())
        assert "Cloudflare" not in text


def test_chinese_ui_uses_consistent_product_and_p6_terms():
    zh = catalog("zh")
    assert zh["nav.clients"] == "MCP 客户端"
    assert zh["cl.col.client"] == "客户端"
    assert zh["tools.profile"] == "工具配置"
    assert zh["srv.transport"] == "传输方式"
    assert zh["srv.port"] == "端口"
    assert zh["xer.counts"] == "作业：{tasks}，逻辑关系：{links}"
    for key, text in zh.items():
        if key.startswith("_"):
            continue
        assert "MCP 客户" not in text or "MCP 客户端" in text, key
    text = "\n".join(zh.values())
    for bad in ("刀具轮廓", "工具轮廓", "运输", "港口", "（跑步）", "请勿再次报价",
                "再次优惠", "读店里", "技能店", "VS 代码", "Primavera 的 MCP", "MCP 适用于",
                "MCP 前往", "甲骨文", "微软 SQL 服务器", "页数", "秘密存储", "API 代币"):
        assert bad not in text, bad


def test_fallback_rtl_and_resolution(monkeypatch):
    assert i18n.set_language("fr") == "fr" and i18n.tr("nav.tools") == "Outils et sécurité"
    assert i18n.tr("db.projects", n=2, eps=1, bl=0).startswith("projets")
    assert i18n.set_language("xx") == "en" and i18n.tr("nav.tools") == "Tools and safety"
    assert i18n.tr("no.such.key") == "no.such.key"
    assert i18n.is_rtl("ar") and not i18n.is_rtl("fr")
    monkeypatch.setattr(i18n, "system_language", lambda: "fr")
    assert i18n.resolve("auto") == "fr"
    assert config.DEFAULTS["language"] == "zh"
    i18n.set_language("en")
