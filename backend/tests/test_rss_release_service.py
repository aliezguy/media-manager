from services.rss_release_service import parse_release_info


def test_parse_release_info_extracts_video_versions_and_preserves_raw_tags():
    info = parse_release_info(
        "Example Show S01E01 2160p UHD BluRay REMUX H.265 HDR10+ DV HQ "
        "DTS-HD MA Atmos 中字 国语"
    )

    assert info["resolution"] == "2160p"
    assert info["source"] == "UHD BluRay"
    assert info["quality"] == "REMUX"
    assert info["video_codec"] == "H.265"
    assert info["hdr"] == ["HDR10+", "Dolby Vision"]
    assert info["audio"] == ["DTS-HD MA", "Atmos"]
    assert info["subtitle"] == ["中字", "国语"]
    assert "HQ" in info["raw_tags"]


def test_parse_release_info_does_not_treat_dv_inside_words_as_dolby_vision():
    info = parse_release_info("The DVD Collection 1080p WEB-DL H.264")

    assert info["resolution"] == "1080p"
    assert info["source"] == "WEB-DL"
    assert info["hdr"] == []
    assert info["raw_tags"] == ["1080p", "WEB-DL", "H.264"]
