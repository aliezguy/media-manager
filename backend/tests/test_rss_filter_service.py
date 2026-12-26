"""Rule evaluation tests for recognized RSS items."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.rss_filter_service import (
    evaluate_item,
    evaluate_item_with_global_rules,
    merge_filter_rules,
    normalize_filter_rules,
)
from services import rss_filter_service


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
        "media_categories": [],
        "include_keywords": [],
        "exclude_keywords": [],
        "years": [],
        "resolutions": [],
        "required_tags": [],
        "exclude_tags": [],
        "free_only": False,
        "mode": "auto",
        "min_seeders": None,
        "exclude_short_drama": False,
        "exclude_mp_subscribed": False,
        "version_policy": "any",
        "unknown_seeders": "hold",
        "unknown_version": "hold",
        "remove_torrent_after_completion": False,
        "free_guard_base_minutes": 30,
        "free_guard_minutes_per_gib": 2,
        "free_pause_before_minutes": 10,
    }


def test_global_rules_use_strict_greater_than_five_for_seeders():
    rules = {"media_types": ["电视剧"], "min_seeders": 5}
    at_threshold = evaluate_item_with_global_rules(
        _item(
            recognition_data={"media_type": "电视剧", "category": "国产剧"},
            raw_data={"swarm_info": {"seeders": 5}},
        ),
        {"enabled": True, **rules},
        {"mode": "auto"},
    )
    above_threshold = evaluate_item_with_global_rules(
        _item(
            recognition_data={"media_type": "电视剧", "category": "国产剧"},
            raw_data={"swarm_info": {"seeders": 6}},
        ),
        {"enabled": True, **rules},
        {"mode": "auto"},
    )

    assert at_threshold == {
        "decision": "reject",
        "reason": "做种数不足：5（要求 > 5）",
    }
    assert above_threshold == {
        "decision": "approve",
        "reason": "符合全部筛选规则",
    }


def test_unknown_seeders_are_pending_instead_of_auto_approved():
    result = evaluate_item_with_global_rules(
        _item(
            recognition_data={"media_type": "电视剧", "category": "国产剧"},
            raw_data={"swarm_info": {"seeders": None}},
        ),
        {"enabled": True, "media_types": ["电视剧"], "min_seeders": 5},
        {"mode": "auto"},
    )

    assert result == {"decision": "pending", "reason": "做种数未知，等待详情补充"}


def test_global_category_short_drama_and_version_rules_are_applied():
    short_drama = evaluate_item_with_global_rules(
        _item(
            title="微短剧 Example",
            recognition_data={"media_type": "电视剧", "category": "国产剧"},
            raw_data={
                "swarm_info": {"seeders": 6},
                "release_info": {"quality_tags": ["WEB-DL"]},
            },
        ),
        {
            "enabled": True,
            "media_types": ["电视剧"],
            "media_categories": ["国产剧"],
            "exclude_short_drama": True,
            "version_policy": "normal_or_dv",
        },
        {"mode": "auto"},
    )
    hq = evaluate_item_with_global_rules(
        _item(
            recognition_data={"media_type": "电视剧", "category": "国产剧"},
            raw_data={
                "swarm_info": {"seeders": 6},
                "release_info": {"quality_tags": ["HQ"]},
            },
        ),
        {"enabled": True, "media_types": ["电视剧"], "version_policy": "normal_or_dv"},
        {"mode": "auto"},
    )

    assert short_drama == {"decision": "reject", "reason": "识别为短剧"}
    assert hq == {"decision": "reject", "reason": "版本 HQ 被排除"}


@pytest.mark.parametrize(
    ("title", "decision", "reason"),
    [
        ("Show.S01E01.2160p.WEB-DL.H265", "approve", "符合全部筛选规则"),
        ("Show.S01E01.2160p.WEB-DL.DV", "approve", "符合全部筛选规则"),
        ("Show.S01E01.2160p.WEB-DL.DV.HDR", "approve", "符合全部筛选规则"),
        ("Show.S01E01.2160p.WEB-DL.DoVi.HDR", "approve", "符合全部筛选规则"),
        ("Show.S01E01.2160p.WEB-DL.HDR", "reject", "版本 HDR 被排除"),
        ("Show.S01E01.2160p.WEB-DL.HDR10+", "reject", "版本 HDR10+ 被排除"),
        ("Show.S01E01.2160p.WEB-DL.HLG", "reject", "版本 HLG 被排除"),
        ("Show.S01E01.2160p.WEB-DL.HQ", "reject", "版本 HQ 被排除"),
        ("Show.S01E01.2160p.WEB-DL.60FPS", "reject", "版本 60FPS 被排除"),
        ("Show.S01E01.2160p.WEB-DL.DV.60FPS", "reject", "版本 60FPS 被排除"),
    ],
)
def test_normal_or_dv_rejects_hq_high_frame_rate_and_hdr_without_dv(
    title, decision, reason
):
    result = evaluate_item_with_global_rules(
        _item(title=title, recognition_data={"media_type": "电视剧"}),
        {"enabled": True, "version_policy": "normal_or_dv"},
        {"mode": "auto"},
    )

    assert result == {"decision": decision, "reason": reason}


def test_mp_subscription_exclusion_rejects_confirmed_and_holds_unknown():
    subscribed = evaluate_item(
        _item(
            recognition_data={"media_type": "电视剧"},
            raw_data={"mp_subscription": {"status": "subscribed"}},
        ),
        {"media_types": ["电视剧"], "exclude_mp_subscribed": True, "mode": "auto"},
    )
    unknown = evaluate_item(
        _item(
            recognition_data={"media_type": "电视剧"},
            raw_data={"mp_subscription": {"status": "unknown"}},
        ),
        {"media_types": ["电视剧"], "exclude_mp_subscribed": True, "mode": "auto"},
    )

    assert subscribed == {"decision": "reject", "reason": "MoviePilot 已有订阅"}
    assert unknown == {
        "decision": "pending",
        "reason": "MoviePilot 订阅状态未知，暂不自动投递",
    }


def test_mp_subscription_exclusion_is_a_rule_without_other_filters():
    result = evaluate_item(
        _item(
            recognition_data={"media_type": "电视剧"},
            raw_data={"mp_subscription": {"status": "not_subscribed"}},
        ),
        {"exclude_mp_subscribed": True, "mode": "auto"},
    )

    assert result == {"decision": "approve", "reason": "符合全部筛选规则"}


def test_feed_rules_cannot_weaken_global_threshold_or_exclusion():
    effective = merge_filter_rules(
        {
            "enabled": True,
            "min_seeders": 5,
            "exclude_short_drama": True,
            "version_policy": "normal_or_dv",
        },
        {"min_seeders": 2, "exclude_short_drama": False, "version_policy": "any"},
    )

    assert effective["min_seeders"] == 5
    assert effective["exclude_short_drama"] is True
    assert effective["version_policy"] == "normal_or_dv"


def test_free_only_rule_defaults_false_and_accepts_only_real_booleans():
    assert normalize_filter_rules({})["free_only"] is False
    assert normalize_filter_rules({"free_only": True})["free_only"] is True
    assert normalize_filter_rules({"free_only": 1})["free_only"] is False
    assert normalize_filter_rules({"free_only": "true"})["free_only"] is False


def test_cleanup_policy_does_not_block_auto_approval_without_filters():
    result = evaluate_item(
        _item(recognition_data={"media_type": "电视剧"}),
        {"remove_torrent_after_completion": True, "mode": "auto"},
    )

    assert result == {"decision": "approve", "reason": "符合全部筛选规则"}


def test_auto_mode_with_no_restrictive_filters_approves_recognized_release():
    result = evaluate_item_with_global_rules(
        _item(recognition_data={"media_type": "电视剧"}),
        {},
        {"mode": "auto"},
    )

    assert result == {"decision": "approve", "reason": "符合全部筛选规则"}


def test_free_only_holds_unknown_and_rejects_confirmed_non_free():
    unknown = evaluate_item_with_global_rules(
        _item(
            recognition_data={"media_type": "电视剧"},
            raw_data={"free_info": {"status": "unknown"}},
        ),
        {},
        {"mode": "auto", "free_only": True},
    )
    paid = evaluate_item_with_global_rules(
        _item(
            recognition_data={"media_type": "电视剧"},
            raw_data={"free_info": {"status": "not_free"}},
        ),
        {},
        {"mode": "auto", "free_only": True},
    )

    assert unknown == {"decision": "pending", "reason": "免费状态未知，等待详情复查"}
    assert paid == {"decision": "reject", "reason": "资源非免费"}


def test_dynamic_rule_results_have_machine_readable_recheck_reasons():
    classify = getattr(rss_filter_service, "get_recheck_reason_code", None)
    assert callable(classify)

    cases = [
        (
            _item(
                recognition_data={"media_type": "电视剧"},
                raw_data={"swarm_info": {"seeders": 5}},
            ),
            {"enabled": True, "min_seeders": 5},
            {"mode": "auto"},
            "seeders_below_minimum",
        ),
        (
            _item(
                recognition_data={"media_type": "电视剧"},
                raw_data={"swarm_info": {"seeders": None}},
            ),
            {"enabled": True, "min_seeders": 5, "unknown_seeders": "hold"},
            {"mode": "auto"},
            "seeders_unknown",
        ),
        (
            _item(
                recognition_data={"media_type": "电视剧"},
                raw_data={"free_info": {"status": "unknown"}},
            ),
            {},
            {"mode": "auto", "free_only": True},
            "free_status_unknown",
        ),
        (
            _item(recognition_data={"media_type": "电视剧"}, title="Series.S01E01"),
            {},
            {"mode": "auto", "version_policy": "normal_or_dv", "unknown_version": "hold"},
            "version_unknown",
        ),
    ]

    for item, global_rules, feed_rules, expected in cases:
        result = evaluate_item_with_global_rules(item, global_rules, feed_rules)
        assert classify(item, result, global_rules, feed_rules) == expected

    explicit_reject = {"enabled": True, "min_seeders": 5, "unknown_seeders": "reject"}
    unknown_item = _item(
        recognition_data={"media_type": "电视剧"},
        raw_data={"swarm_info": {"seeders": None}},
    )
    result = evaluate_item_with_global_rules(unknown_item, explicit_reject, {"mode": "auto"})
    assert classify(unknown_item, result, explicit_reject, {"mode": "auto"}) is None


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
