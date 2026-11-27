import pytest

from backend.services.media_delivery import parse_range
from backend.services.metadata_extractor import parse_filename, placeholder_svg, quality_label


@pytest.mark.parametrize("name,title,year,langs", [
    ("Alappuzha.Gymkhana.2025.1080p.AMZN.WEB.DL.HEVC.DDP5.1.640k-D.mkv", "Alappuzha Gymkhana", 2025, []),
    ("Avengers_Endgame_Encore_2026_Original_1080p_HD.mp4", "Avengers Endgame Encore", 2026, []),
    ("Idhayam Murali (2026) HDRip Single Part (1080p) HEVC.mp4", "Idhayam Murali", 2026, []),
    ("Moviesda.Mobi - Double Occupancy 2026 Original 1080p HD (3.6 GB).mp4", "Double Occupancy", 2026, []),
    ("@SonyTamizh - Thallumaala (2022) Malayalam HQ HDRip.mkv", "Thallumaala", 2022, ["Malayalam"]),
    ("Murder_in_Galicia_2026_Season_01_Epi_01_.mp4", "Murder in Galicia S01E01", 2026, []),
    ("Your Name (Kimi no Na wa) 2016 720p HD.mp4", "Your Name (Kimi no Na wa)", 2016, []),
    ("Ne Zha 2 2025 1080p 10bit AMZN WEBRip HEVC x265 [ iT Hin.mkv", "Ne Zha 2", 2025, ["Hindi"]),
    ("Ullathai Allitha Tamil Full Movie.mp4", "Ullathai Allitha", None, ["Tamil"]),
    ("M.S.Dhoni.mp4", "M.S.Dhoni", None, []),
    ("kgf2.mp4", "Kgf2", None, []),
    ("Kuttram 23.mp4", "Kuttram 23", None, []),
    ("Weathering With You [2019] [1080p] [Dual] @Anime_Gallery.mkv", "Weathering With You", 2019, ["Dual Audio"]),
])
def test_parse_filename(name, title, year, langs):
    p = parse_filename(name)
    assert (p.title, p.year, p.languages) == (title, year, langs)


def test_quality_label():
    assert [quality_label(h) for h in (None, 360, 480, 720, 1080, 2160)] == \
        ["Unknown", "SD", "480p", "720p", "1080p", "4K"]
    assert quality_label(800, 1920) == "1080p" and quality_label(272, 640) == "SD"  # widescreen crops


def test_placeholder_is_stable_svg():
    a, b = placeholder_svg("Some Film", 2020), placeholder_svg("Some Film", 2020)
    assert a == b and a.startswith("<svg") and "Some Film" in a and "2020" in a


@pytest.mark.parametrize("header,size,expected", [
    ("bytes=0-99", 1000, (0, 99)), ("bytes=500-", 1000, (500, 999)), ("bytes=-100", 1000, (900, 999)),
    ("bytes=900-5000", 1000, (900, 999)), ("bytes=1000-", 1000, "invalid"), ("bytes=5-1", 1000, "invalid"),
    ("bytes=0-1,5-9", 1000, None), ("items=0-1", 1000, None), ("bytes=-0", 1000, "invalid"),
])
def test_parse_range(header, size, expected):
    assert parse_range(header, size) == expected
