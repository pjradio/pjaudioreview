#!/usr/bin/env python3
"""Analyze audio levels in H264/H265 MP4 files."""

import json
import math
import re
import subprocess
import sys


def format_timecode(seconds):
    """Convert seconds to HH:MM:SS.mmm timecode."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def parse_frame_stats(stdout):
    """Parse ametadata output, returning list of (pts_time, rms, peak) tuples."""
    frames = []
    current_time = None
    current_rms = None
    current_peak = None

    for line in stdout.splitlines():
        time_match = re.search(r"pts_time:([\d.]+)", line)
        if time_match:
            # Save previous frame if complete
            if current_time is not None:
                frames.append((current_time, current_rms, current_peak))
            current_time = float(time_match.group(1))
            current_rms = None
            current_peak = None
        elif "lavfi.astats.Overall.RMS_level=" in line:
            val_str = line.split("=")[-1].strip()
            try:
                val = float(val_str)
                if val != float("-inf"):
                    current_rms = val
            except ValueError:
                pass
        elif "lavfi.astats.Overall.Peak_level=" in line:
            val_str = line.split("=")[-1].strip()
            try:
                val = float(val_str)
                if val != float("-inf"):
                    current_peak = val
            except ValueError:
                pass

    # Don't forget the last frame
    if current_time is not None:
        frames.append((current_time, current_rms, current_peak))

    return frames


def analyze_audio(filepath):
    """Analyze audio levels in an MP4 file using ffmpeg."""

    # Verify the file has an audio stream
    probe_cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", "-select_streams", "a", filepath
    ]
    result = subprocess.run(probe_cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Error: could not probe file: {filepath}")
        sys.exit(1)

    streams = json.loads(result.stdout).get("streams", [])
    if not streams:
        print(f"Error: no audio stream found in {filepath}")
        sys.exit(1)

    codec = streams[0].get("codec_name", "unknown")
    sample_rate = streams[0].get("sample_rate", "unknown")
    channels = streams[0].get("channels", "unknown")

    # Use volumedetect for overall mean level
    vol_cmd = [
        "ffmpeg", "-i", filepath, "-af", "volumedetect",
        "-f", "null", "-"
    ]
    result = subprocess.run(vol_cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Error analyzing audio: {result.stderr}")
        sys.exit(1)

    mean_volume = None
    for line in result.stderr.splitlines():
        if "mean_volume:" in line:
            mean_volume = float(line.split("mean_volume:")[1].strip().split()[0])

    if mean_volume is None:
        print("Error: could not parse average audio level from ffmpeg output")
        sys.exit(1)

    # EBU R128 loudness measurement (same standard YouTube uses)
    lufs_cmd = [
        "ffmpeg", "-i", filepath, "-af", "ebur128=peak=true",
        "-f", "null", "-"
    ]
    result = subprocess.run(lufs_cmd, capture_output=True, text=True)

    integrated_lufs = None
    loudness_range = None
    true_peak = None
    for line in result.stderr.splitlines():
        line = line.strip()
        if line.startswith("I:") and "LUFS" in line:
            integrated_lufs = float(line.split("I:")[1].strip().split()[0])
        elif line.startswith("LRA:") and "LU" in line:
            loudness_range = float(line.split("LRA:")[1].strip().split()[0])
        elif line.startswith("Peak:") and "dBFS" in line:
            true_peak = float(line.split("Peak:")[1].strip().split()[0])

    # Per-frame scan for RMS and peak with timestamps
    frame_cmd = [
        "ffmpeg", "-i", filepath, "-af",
        "astats=metadata=1:reset=1,"
        "ametadata=print:file=-:key=lavfi.astats.Overall.RMS_level,"
        "ametadata=print:file=-:key=lavfi.astats.Overall.Peak_level",
        "-f", "null", "-"
    ]
    result = subprocess.run(frame_cmd, capture_output=True, text=True)

    frames = parse_frame_stats(result.stdout)

    # Find lowest RMS frame, peak frame, and speech-only average
    SPEECH_THRESHOLD_DBFS = -40.0  # frames louder than this are likely speech
    lowest_level = None
    lowest_time = None
    peak_level = None
    peak_time = None
    speech_linear_sum = 0.0
    speech_frame_count = 0

    for pts_time, rms, peak in frames:
        if rms is not None:
            if lowest_level is None or rms < lowest_level:
                lowest_level = rms
                lowest_time = pts_time
            if rms > SPEECH_THRESHOLD_DBFS:
                speech_linear_sum += 10 ** (rms / 10)
                speech_frame_count += 1
        if peak is not None:
            if peak_level is None or peak > peak_level:
                peak_level = peak
                peak_time = pts_time

    speech_avg_dbfs = None
    if speech_frame_count > 0:
        speech_avg_dbfs = 10 * math.log10(speech_linear_sum / speech_frame_count)

    # Print results
    print(f"\nAudio Analysis: {filepath}")
    print(f"{'─' * 55}")
    print(f"  Codec:        {codec}")
    print(f"  Sample rate:  {sample_rate} Hz")
    print(f"  Channels:     {channels}")
    print(f"{'─' * 55}")

    if lowest_level is not None:
        print(f"  Lowest level:   {lowest_level:>8.2f} dBFS  at {format_timecode(lowest_time)}")
    else:
        print(f"  Lowest level:   (silent/unavailable)")

    print(f"  Average level:  {mean_volume:>8.2f} dBFS")

    if speech_avg_dbfs is not None:
        print(f"  Speech average: {speech_avg_dbfs:>8.2f} dBFS  ({speech_frame_count} frames > {SPEECH_THRESHOLD_DBFS:.0f} dBFS)")
    else:
        print(f"  Speech average: (no frames above {SPEECH_THRESHOLD_DBFS:.0f} dBFS detected)")

    if peak_level is not None:
        print(f"  Peak level:     {peak_level:>8.2f} dBFS  at {format_timecode(peak_time)}")
    else:
        print(f"  Peak level:     (unavailable)")

    print(f"{'─' * 55}")

    if peak_level is not None and peak_level >= 0.0:
        print(f"  ⚠  CLIPPING DETECTED — peak reached {peak_level:.2f} dBFS"
              f" at {format_timecode(peak_time)}")
    else:
        print(f"  No clipping detected (peak is below 0 dBFS)")

    # LUFS section
    TARGET_LUFS = -14.0
    if integrated_lufs is not None:
        print(f"\n{'─' * 55}")
        print(f"  Loudness (EBU R128 / YouTube-style)")
        print(f"{'─' * 55}")
        print(f"  Integrated:     {integrated_lufs:>8.1f} LUFS")
        if loudness_range is not None:
            print(f"  Loudness range: {loudness_range:>8.1f} LU")
        if true_peak is not None:
            print(f"  True peak:      {true_peak:>8.1f} dBFS")
        print(f"{'─' * 55}")

        delta = integrated_lufs - TARGET_LUFS
        if abs(delta) <= 1.0:
            print(f"  Loudness is on target ({TARGET_LUFS:.0f} LUFS)")
        elif delta > 0:
            print(f"  {delta:+.1f} LUFS — audio is {abs(delta):.1f} LU too loud"
                  f" (target: {TARGET_LUFS:.0f} LUFS)")
        else:
            print(f"  {delta:+.1f} LUFS — audio is {abs(delta):.1f} LU too quiet"
                  f" (target: {TARGET_LUFS:.0f} LUFS)")

    print()


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <file.mp4>")
        sys.exit(1)

    for filepath in sys.argv[1:]:
        analyze_audio(filepath)


if __name__ == "__main__":
    main()
