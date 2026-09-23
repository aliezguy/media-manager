"""Rule evaluation tests for recognized RSS items."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.rss_filter_service import evaluate_item, normalize_filter_rules


def _item(
    *,
    title: str = "Example.Show.S01E01.2160p.HDR",
    recognition_data: dict | None = None,
    raw_data: dict | None = None,
):
    return SimpleNamespace(
        title=title,
        recognition_data=recognition_data,
        raw_data=raw_data or {},
    )


def test_normalize_rules_fills_omitted_arrays_and_ignores_unknown_keys():
    assert normalize_filter_rules(
        {
            "media_types": [" 电视剧 ", "电视剧", "综艺"],
            "mode": "auto",
            "future_option": ["ignored"],
        }
    ) == {
        "media_types": ["电视剧", "综艺"],
        "include_keywords": [],
        "exclude_keywords": [],
        "years": [],
        "resolutions": [],
        "required_tags": [],
        "exclude_tags": [],
        "free_only": False,
        "mode": "auto",
    }


def test_free_only_rule_defaults_false_and_accepts_only_real_booleans():
    assert normalize_filter_rules({})["free_only"] is False
    assert normalize_filter_rules({"free_only": True})["free_only"] is True
    assert normalize_filter_rules({"free_only": 1})["free_only"] is False
    assert normalize_filter_rules({"free_only": "true"})["free_only"] is False


def test_version_rules_require_resolution_and_exclude_quality_tag():
    item = _item(
        recognition_data={"media_type": "电视剧"},
        raw_data={
            "release_info": {
                "resolution": "2160p",
                "quality_tags": ["WEB-DL"],
                "raw_tags": ["2160p", "WEB-DL"],
            }
        },
    )

    accepted = evaluate_item(
        item, {"resolutions": ["2160p"], "exclude_tags": ["HQ"], "mode": "auto"}
    )
    rejected = evaluate_item(
        item, {"resolutions": ["2160p"], "exclude_tags": ["WEB-DL"], "mode": "auto"}
    )

    assert accepted["decision"] == "approve"
    assert rejected["decision"] == "reject"
    assert rejected["reason"] == "命中排除标签：WEB-DL"


def test_version_rules_fall_back_to_legacy_title_when_release_info_missing():
    result = evaluate_item(
        _item(
            title="Example.Show.S01E01.2160p.HQ",
            recognition_data={"media_type": "电视剧"},
        ),
        {"resolutions": ["2160p"], "exclude_tags": ["HQ"], "mode": "auto"},
    )

    assert result["decision"] == "reject"
    assert result["reason"] == "命中排除标签：HQ"


def test_missing_recognition_and_empty_rules_remain_pending():
    assert evaluate_item(_item(recognition_data=None), {"media_types": ["电视剧"]}) == {
        "decision": "pending",
        "reason": "缺少媒体识别结果",
    }
    assert evaluate_item(
        _item(recognition_data={"media_type": "电视剧"}),
        {"mode": "manual"},
    ) == {
        "decision": "pending",
        "reason": "未配置筛选条件",
    }


@pytest.mark.parametrize("media_type", ["电视剧", "tv", "综艺", "纪录片"])
def test_supported_tv_variety_and_documentary_match_without_requiring_season(
    media_type,
):
    result = evaluate_item(
        _item(
            recognition_data={
                "title": "Example",
                "media_type": media_type,
                "year": "2026",
                "season": None,
                "raw": {},
            }
        ),
        {"media_types": [media_type], "years": [2026], "mode": "auto"},
    )

    assert result == {"decision": "approve", "reason": "符合全部筛选规则"}


def test_exclude_keyword_wins_over_an_include_keyword_match():
    result = evaluate_item(
        _item(
            title="Example.Show.2160p.HDR.DV",
            recognition_data={"media_type": "电视剧", "raw": {}},
        ),
        {
            "include_keywords": ["Example"],
            "exclude_keywords": ["DV"],
            "mode": "auto",
        },
    )

    assert result == {"decision": "reject", "reason": "命中排除关键词：DV"}


@pytest.mark.parametrize(
    ("rules", "reason"),
    [
        ({"include_keywords": ["WEB-DL"]}, "未命中包含关键词：WEB-DL"),
        ({"media_types": ["电影"]}, "媒体类型不匹配：电视剧"),
        ({"years": [2025]}, "年份不匹配：2026"),
        ({"resolutions": ["1080p"]}, "分辨率不匹配：4K"),
        ({"required_tags": ["Atmos"]}, "缺少必需标签：Atmos"),
    ],
)
def test_first_non_matching_condition_has_a_stable_reject_reason(rules, reason):
    result = evaluate_item(
        _item(
            recognition_data={
                "media_type": "电视剧",
                "year": "2026",
                "resolution": "4K",
                "tags": ["HDR"],
                "raw": {},
            }
        ),
        {**rules, "mode": "auto"},
    )

    assert result == {"decision": "reject", "reason": reason}


def test_resolution_and_tags_are_read_from_recognition_raw_data():
    result = evaluate_item(
        _item(
            recognition_data={
                "media_type": "纪录片",
                "year": 2026,
                "season": None,
                "raw": {
                    "media_info": {
                        "resource_pix": "2160p",
                        "tags": ["HDR", "Dolby Vision"],
                    }
                },
            }
        ),
        {
            "resolutions": ["4K"],
            "required_tags": ["hdr", "Dolby Vision"],
            "mode": "auto",
        },
    )

    assert result == {"decision": "approve", "reason": "符合全部筛选规则"}


def test_unknown_media_type_stays_pending_instead_of_being_rejected():
    result = evaluate_item(
        _item(recognition_data={"media_type": "未知类型", "year": "2026"}),
        {"media_types": ["电视剧"], "mode": "auto"},
    )

    assert result == {
        "decision": "pending",
        "reason": "不支持的媒体类型：未知类型",
    }


def test_unknown_media_type_stays_pending_even_when_keyword_rules_would_reject():
    result = evaluate_item(
        _item(
            title="Unknown.Show.BANNED",
            recognition_data={"media_type": "未知类型", "year": "2026"},
        ),
        {
            "include_keywords": ["WEB-DL"],
            "exclude_keywords": ["BANNED"],
            "mode": "auto",
        },
    )

    assert result == {
        "decision": "pending",
        "reason": "不支持的媒体类型：未知类型",
    }


def test_missing_media_type_stays_pending_even_when_excluded_keyword_matches():
    result = evaluate_item(
        _item(
            title="Unclassified.Show.BANNED",
            recognition_data={"title": "Unclassified Show", "year": "2026"},
        ),
        {"exclude_keywords": ["BANNED"], "mode": "auto"},
    )

    assert result == {
        "decision": "pending",
        "reason": "媒体类型缺失，等待人工确认",
    }


def test_evaluation_never_calls_qb(monkeypatch):
    from services import qb_service

    monkeypatch.setattr(
        qb_service,
        "get_qb_client",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("rule evaluation must not call qB")
        ),
    )

    assert evaluate_item(
        _item(recognition_data={"media_type": "电视剧"}),
        {"media_types": ["电视剧"], "mode": "auto"},
    )["decision"] == "approve"


@pytest.mark.parametrize(
    ("rules", "preview"),
    [
        ({"media_types": ["电视剧"]}, "符合全部筛选规则"),
        ({"exclude_keywords": ["Example"]}, "命中排除关键词：Example"),
    ],
)
def test_manual_mode_keeps_rule_results_pending_as_preview(rules, preview):
    result = evaluate_item(
        _item(recognition_data={"media_type": "电视剧"}),
        {**rules, "mode": "manual"},
    )

    assert result["decision"] == "pending"
    assert "手动审核模式" in result["reason"]
    assert preview in result["reason"]
