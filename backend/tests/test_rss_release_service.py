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


def test_parse_release_info_recognizes_dovi_as_dolby_vision():
    info = parse_release_info("Show.S01E01.2160p.WEB-DL.DoVi.HDR")

    assert info["hdr"] == ["Dolby Vision", "HDR"]


def test_parse_release_info_does_not_treat_dv_inside_words_as_dolby_vision():
    info = parse_release_info("The DVD Collection 1080p WEB-DL H.264")

    assert info["resolution"] == "1080p"
    assert info["source"] == "WEB-DL"
    assert info["hdr"] == []
    assert info["raw_tags"] == ["1080p", "WEB-DL", "H.264"]


def test_parse_release_info_keeps_terminal_release_group_separate_from_version():
    adweb = parse_release_info("[电视剧]Show.S01E01.2160p.WEB-DL.DV-ADWeb[剧名]")
    hhweb = parse_release_info("Show.S01E02.2160p.WEB-DL-HHWEB.mkv")
    composite = parse_release_info("Show.S01E03.2160p.DV-BiVerse@ADWeb")

    assert adweb["release_group"] == "ADWeb"
    assert hhweb["release_group"] == "HHWEB"
    assert composite["release_group"] == "BiVerse@ADWeb"
    assert parse_release_info("Show.S01E04.2160p.WEB-DL.DV")["release_group"] is None
    assert parse_release_info("Show.S01E04-2160p")["release_group"] is None
    assert parse_release_info("Show.S01E04-60FPS")["release_group"] is None
