"""The fake-FLAC check: a lossy encoder's cutoff in a FLAC's spectrum makes a Soulseek file a miss."""
import subprocess

import pytest

from cadence.fetch import spectral
from cadence.fetch.fallback import fallbacks_from_env
from tests.fetch_fakes import FFMPEG, FakeFallback
from tests.test_fetch_fallback import FULL, REL, events, gives, lossy_run
from tests.test_fetch_run import aac, dirs, needs_ffmpeg, rows, seed  # noqa: F401


def _has_encoder(name: str) -> bool:
    if not FFMPEG:
        return False
    return name in subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout


needs_lame = pytest.mark.skipif(not _has_encoder("libmp3lame"), reason="ffmpeg without libmp3lame")


def pink_flac(path, seconds=4) -> bytes:
    """Full-band noise: the spectrum of a real recording only rolls off."""
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"anoisesrc=color=pink:duration={seconds}:sample_rate=44100:amplitude=0.3:seed=7",
                    "-ac", "2", "-c:a", "flac", "-sample_fmt", "s16", str(path)], check=True)
    return path.read_bytes()


def transcoded_flac(path, bitrate="320k", seconds=4) -> bytes:
    """The same noise through MP3 and back to FLAC: what a fake FLAC on Soulseek is."""
    real = path.with_name(path.stem + ".src.flac")
    pink_flac(real, seconds)
    mp3 = path.with_suffix(".mp3")
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(real), "-c:a", "libmp3lame", "-b:a", bitrate, str(mp3)],
                   check=True)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(mp3), "-c:a", "flac", "-sample_fmt", "s16", str(path)],
                   check=True)
    return path.read_bytes()


def test_a_gradual_roll_off_is_not_a_cutoff():
    assert spectral.find_cutoff({15000: -42, 16000: -43, 17000: -44, 18000: -45, 19000: -46, 20000: -48,
                                 21000: -52}) is None


def test_a_cliff_within_two_khz_is_a_cutoff():
    levels = {15000: -45, 16000: -47, 17000: -48, 18000: -51, 19000: -56, 20000: -69, 21000: -107}
    assert spectral.find_cutoff(levels) == 19000  # 18 -> 20 kHz falls 18 dB (a roll-off), 19 -> 21 kHz 51 dB
    assert "falls 51 dB between 19 and 21 kHz" in spectral.Spectrum(levels, 19000).summary()


def test_an_empty_band_is_not_read_as_a_cliff():  # a quiet track or a pure tone: nothing up there either way
    assert spectral.find_cutoff({15000: -110, 16000: -140, 17000: float("-inf"), 18000: float("-inf")}) is None


@needs_ffmpeg
def test_analyse_tells_real_noise_from_its_mp3_transcode(tmp_path):
    pink_flac(tmp_path / "real.flac")
    assert not spectral.analyse(tmp_path / "real.flac", FFMPEG, 4, 44100).lossy


@needs_ffmpeg
@needs_lame
@pytest.mark.parametrize("bitrate", ["128k", "320k"])
def test_analyse_finds_the_cutoff_of_an_mp3_transcode(tmp_path, bitrate):
    transcoded_flac(tmp_path / "fake.flac", bitrate)
    found = spectral.analyse(tmp_path / "fake.flac", FFMPEG, 4, 44100)
    assert found.lossy and found.cutoff_hz >= 15000


def test_probes_above_nyquist_are_skipped(tmp_path):
    asked = []

    def run(cmd, **kw):
        asked.append(next(a for a in cmd if a.startswith("aformat")))
        return subprocess.CompletedProcess(cmd, 0, "", "RMS level dB: -50.0\n")
    spectral.analyse(tmp_path / "x.flac", "ffmpeg", 200, 32000, run=run)  # 32 kHz: nothing above 15 kHz to measure
    assert len(asked) == 1 and "highpass=f=15000" in asked[0]


@needs_ffmpeg
@needs_lame
def test_a_transcoded_soulseek_file_is_a_miss_and_the_next_source_is_tried(aac, dirs, tmp_path):
    conn, a = seed(1)
    fake = FakeFallback("soulseek", gives(transcoded_flac(tmp_path / "fake.flac")))
    fake.spectral_check = True
    good = FakeFallback("orpheus", gives(pink_flac(tmp_path / "real.flac")))
    res, _ = lossy_run(conn, aac, dirs, [fake, good])
    assert (res["placed"], res["via_fallback"]) == (1, 1) and rows(conn)[0]["source"] == "orpheus"
    [(_, miss)] = events(conn, "fetch.fallback_miss")
    assert miss["source"] == "soulseek" and "looks transcoded" in miss["reason"]
    assert (dirs[1] / REL).is_file()


@needs_ffmpeg
def test_a_real_soulseek_flac_passes_the_check(aac, dirs, tmp_path):
    conn, a = seed(1)
    fb = FakeFallback("soulseek", gives(pink_flac(tmp_path / "real.flac")))
    fb.spectral_check = True
    res, _ = lossy_run(conn, aac, dirs, [fb])
    assert res["placed"] == 1 and rows(conn)[0]["source"] == "soulseek"


def test_the_check_is_on_for_soulseek_and_off_for_orpheus_by_default():
    fbs, err = fallbacks_from_env(["soulseek", "orpheus"], FULL)
    assert err is None and [f.spectral_check for f in fbs] == [True, False]
    fbs, _ = fallbacks_from_env(["soulseek", "orpheus"], {**FULL, "CADENCE_SPECTRAL_CHECK": "all"})
    assert [f.spectral_check for f in fbs] == [True, True]
    fbs, _ = fallbacks_from_env(["soulseek", "orpheus"], {**FULL, "CADENCE_SPECTRAL_CHECK": "off"})
    assert [f.spectral_check for f in fbs] == [False, False]
    assert "CADENCE_SPECTRAL_CHECK" in fallbacks_from_env(["soulseek"], {**FULL, "CADENCE_SPECTRAL_CHECK": "x"})[1]
