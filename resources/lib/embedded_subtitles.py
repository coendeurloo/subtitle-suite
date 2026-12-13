"""Extract fast, time-distributed samples of an embedded English track."""

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

from .background_jobs import JobCancelled
from . import pysubs2


TEXT_CODECS = {'subrip', 'ass', 'ssa', 'mov_text', 'webvtt', 'text'}
CACHE_VERSION = 3


def _run(command, timeout, cancel_event, progress_callback=None):
    options = {}
    if os.name == 'nt':
        options['creationflags'] = subprocess.CREATE_NO_WINDOW
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
    deadline = time.monotonic() + timeout
    output_chunks, error_chunks = [], []

    def collect(stream, chunks):
        try:
            for chunk in iter(stream.readline, b''):
                chunks.append(chunk)
        finally:
            stream.close()

    readers = [threading.Thread(target=collect, args=(stream, chunks), daemon=True)
               for stream, chunks in ((process.stdout, output_chunks), (process.stderr, error_chunks))]
    for reader in readers:
        reader.start()
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelled()
            if time.monotonic() >= deadline:
                raise RuntimeError('Embedded subtitle extraction timed out')
            try:
                process.wait(timeout=0.2)
                for reader in readers:
                    reader.join()
                output, error = b''.join(output_chunks), b''.join(error_chunks)
                if process.returncode:
                    raise RuntimeError(error.decode('utf-8', errors='replace')[-300:])
                if progress_callback is not None:
                    progress_callback(output)
                return output
            except subprocess.TimeoutExpired:
                if progress_callback is not None:
                    progress_callback(b''.join(output_chunks))
                continue
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for reader in readers:
            reader.join(timeout=1)


def _english_streams(streams):
    candidates = []
    for stream in streams:
        tags = stream.get('tags', {})
        disposition = stream.get('disposition', {})
        title = str(tags.get('title', '')).lower()
        if (str(tags.get('language', '')).lower() not in ('en', 'eng', 'english') or
                stream.get('codec_name') not in TEXT_CODECS or disposition.get('forced') or
                disposition.get('comment') or re.search(r'\b(forced|commentary|signs|songs)\b', title)):
            continue
        candidates.append(stream)
    return sorted(candidates, key=lambda stream: (
        -int(bool(stream.get('disposition', {}).get('default'))),
        int(bool(stream.get('disposition', {}).get('hearing_impaired'))),
        int(stream['index']),
    ))


def get_reference_windows(reference_path):
    """Return sampled cue windows (ms) recorded alongside a cached reference."""
    if not reference_path or not reference_path.endswith('.en.srt'):
        return []
    marker = reference_path[:-len('.en.srt')] + '.json'
    try:
        with open(marker, encoding='utf-8') as handle:
            metadata = json.load(handle)
        return [tuple(map(int, window)) for window in metadata.get('windows_ms', [])
                if isinstance(window, (list, tuple)) and len(window) == 2]
    except (OSError, ValueError, TypeError):
        return []


def _result(path, track_found, windows_ms=None, error=''):
    return {
        'path': path or '',
        'track_found': bool(track_found),
        'sampled': bool(windows_ms),
        'windows_ms': list(windows_ms or []),
        'error': error,
    }


def extract_english_reference(video_path, cache_dir, tools_dir='', cancel_event=None, progress_callback=None,
                              return_details=False):
    def report(percent, message, detail=''):
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelled()
        if progress_callback is not None:
            progress_callback(percent, message, detail)

    report(0, 'Preparing embedded English subtitles for SmartSync...')
    if not os.path.isfile(video_path):
        return ''
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg and tools_dir:
        candidate = os.path.join(tools_dir, 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        if os.path.isfile(candidate):
            ffmpeg = candidate
    if not ffmpeg:
        return ''
    ffprobe = os.path.join(os.path.dirname(ffmpeg), 'ffprobe.exe' if os.name == 'nt' else 'ffprobe')
    if not os.path.isfile(ffprobe):
        ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        return ''

    info = os.stat(video_path)
    identity = json.dumps([CACHE_VERSION, os.path.realpath(video_path), info.st_size, info.st_mtime_ns])
    key = hashlib.sha256(identity.encode('utf-8')).hexdigest()
    os.makedirs(cache_dir, exist_ok=True)
    output = os.path.join(cache_dir, key + '.en.srt')
    marker = os.path.join(cache_dir, key + '.json')
    report(2, 'Looking for a saved embedded English reference...')
    try:
        with open(marker, encoding='utf-8') as handle:
            cached = json.load(handle)
        if not isinstance(cached, dict):
            cached = {}
        if cached.get('absent'):
            report(100, 'No full embedded English text subtitles found.')
            details = _result('', False)
            return details if return_details else ''
        if cached.get('track_found') and cached.get('unavailable'):
            details = _result('', True, error=cached.get('error', ''))
            return details if return_details else ''
        with open(output, 'rb') as handle:
            if cached.get('sha256') == hashlib.sha256(handle.read()).hexdigest():
                windows = cached.get('windows_ms', [])
                report(100, 'Using cached embedded English samples for SmartSync.')
                details = _result(output, cached.get('track_found', True), windows)
                return details if return_details else output
    except (OSError, ValueError):
        pass

    report(5, 'Finding the embedded English subtitle track...')
    probe = json.loads(_run([
        ffprobe, '-v', 'error', '-select_streams', 's', '-show_streams', '-show_format', '-of', 'json', video_path,
    ], 8, cancel_event))
    streams = _english_streams(probe.get('streams', []))
    try:
        duration = float(probe.get('format', {}).get('duration', 0))
    except (TypeError, ValueError):
        duration = 0
    if not streams:
        metadata = {'absent': True, 'track_found': False}
        with open(marker + '.tmp-' + uuid.uuid4().hex, 'w', encoding='utf-8') as handle:
            json.dump(metadata, handle)
            temporary_marker = handle.name
        os.replace(temporary_marker, marker)
        report(100, 'No full embedded English text subtitles found.')
        details = _result('', False)
        return details if return_details else ''

    # Seeking into a Matroska file lets ffmpeg demux only a few short windows
    # instead of scanning every packet in a multi-gigabyte movie. Spread the
    # windows across the timeline so SmartSync can still spot offsets and cuts.
    window_count = 5 if duration >= 3600 else 3
    window_seconds = min(180.0, max(30.0, duration / float(window_count * 3))) if duration else 90.0
    centers = ([0.04, 0.27, 0.50, 0.73, 0.96] if window_count == 5 else [0.08, 0.50, 0.92])
    windows = []
    for center in centers:
        start = max(0.0, min(max(0.0, duration - window_seconds), center * duration - window_seconds / 2.0))
        end = min(duration, start + window_seconds) if duration else start + window_seconds
        candidate = (int(round(start * 1000)), int(round(end * 1000)))
        if candidate[1] > candidate[0] and candidate not in windows:
            windows.append(candidate)

    stream = streams[0]
    subtitles = pysubs2.SSAFile()
    used_windows = []
    total_windows = max(1, len(windows))
    extraction_error = ''
    for index, (start_ms, end_ms) in enumerate(windows):
        temporary = output + '.' + uuid.uuid4().hex + '.srt'
        try:
            report(8 + int(80.0 * index / total_windows),
                   'Reading embedded English subtitle samples...',
                   'Sample %d of %d' % (index + 1, total_windows))
            command = [
                ffmpeg, '-v', 'error', '-nostdin', '-copyts', '-ss', '%.3f' % (start_ms / 1000.0),
                '-i', video_path, '-to', '%.3f' % (end_ms / 1000.0),
                '-map', '0:%d' % int(stream['index']),
            ]
            command += ['-c:s', 'copy' if stream.get('codec_name') == 'subrip' else 'srt',
                        '-f', 'srt', '-y', temporary]
            _run(command, 20, cancel_event)
            if not os.path.getsize(temporary):
                continue
            sample = pysubs2.load(temporary, encoding='utf-8-sig')
            events = [event for event in sample.events if event.plaintext.strip()
                      and event.end > start_ms and event.start < end_ms]
            if len(events) >= 3:
                for event in events:
                    subtitles.events.append(copy.deepcopy(event))
                used_windows.append([start_ms, end_ms])
        except JobCancelled:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            extraction_error = str(exc)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)

    if len(subtitles.events) < 8 or len(used_windows) < 2:
        metadata = {
            'track_found': True,
            'unavailable': True,
            'stream_index': int(stream['index']),
            'error': extraction_error or 'Too few English cues were readable in the sampled windows.',
        }
        with open(marker + '.tmp-' + uuid.uuid4().hex, 'w', encoding='utf-8') as handle:
            json.dump(metadata, handle)
            temporary_marker = handle.name
        os.replace(temporary_marker, marker)
        details = _result('', True, error=metadata['error'])
        return details if return_details else ''

    subtitles.events.sort(key=lambda event: (event.start, event.end))
    report(92, 'Saving sampled embedded English subtitles for SmartSync...')
    subtitles.save(output, encoding='utf-8', format_='srt')
    with open(output, 'rb') as handle:
        metadata = {
            'sha256': hashlib.sha256(handle.read()).hexdigest(),
            'track_found': True,
            'stream_index': int(stream['index']),
            'windows_ms': used_windows,
            'sampled': True,
        }
    with open(marker + '.tmp-' + uuid.uuid4().hex, 'w', encoding='utf-8') as handle:
        json.dump(metadata, handle)
        temporary_marker = handle.name
    os.replace(temporary_marker, marker)
    report(100, 'Embedded English samples ready. Syncing external subtitles next.')
    details = _result(output, True, used_windows)
    return details if return_details else output


def extract_full_english(video_path, cache_dir, tools_dir='', cancel_event=None, progress_callback=None):
    """Extract the complete selected English text stream for playback."""
    if not os.path.isfile(video_path):
        raise RuntimeError('Video file is not accessible for subtitle extraction.')
    ffmpeg = shutil.which('ffmpeg') or os.path.join(tools_dir, 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    ffprobe = os.path.join(os.path.dirname(ffmpeg), 'ffprobe.exe' if os.name == 'nt' else 'ffprobe')
    if not os.path.isfile(ffprobe):
        ffprobe = shutil.which('ffprobe')
    if not os.path.isfile(ffmpeg) or not ffprobe:
        raise RuntimeError('FFmpeg tools are required to extract subtitles.')
    stat = os.stat(video_path)
    key = hashlib.sha256(json.dumps(['full-english-v1', os.path.realpath(video_path), stat.st_size, stat.st_mtime_ns]).encode('utf-8')).hexdigest()
    os.makedirs(cache_dir, exist_ok=True)
    output = os.path.join(cache_dir, key + '.full.en.srt')
    if os.path.isfile(output) and os.path.getsize(output) > 0:
        if progress_callback:
            progress_callback(100, 'Using saved English subtitles.', '')
        return output
    if progress_callback:
        progress_callback(5, 'Finding the English subtitle in the video...', '')
    probe = json.loads(_run([ffprobe, '-v', 'error', '-select_streams', 's', '-show_streams', '-show_format', '-of', 'json', video_path], 15, cancel_event))
    streams = _english_streams(probe.get('streams', []))
    if not streams:
        raise RuntimeError('No supported English text subtitle found in this video.')
    stream = streams[0]
    try:
        duration = float(probe.get('format', {}).get('duration', 0))
    except (TypeError, ValueError):
        duration = 0
    temp = output + '.' + uuid.uuid4().hex + '.srt'
    try:
        if progress_callback:
            progress_callback(10, 'Extracting the complete English subtitle...', 'Large videos can take a while.')
        command = [ffmpeg, '-v', 'error', '-nostdin', '-progress', 'pipe:1', '-nostats', '-copyts', '-i', video_path, '-map', '0:%d' % int(stream['index']),
                   '-c:s', 'copy' if stream.get('codec_name') == 'subrip' else 'srt', '-f', 'srt', '-y', temp]
        def extraction_progress(data):
            if not progress_callback or duration <= 0:
                return
            times = re.findall(rb'(?:^|\n)out_time_us=(\d+)', data)
            if times:
                fraction = max(0.0, min(1.0, int(times[-1]) / 1000000.0 / duration))
                progress_callback(10 + int(85 * fraction), 'Extracting English from the video...', '%d%% of video read' % int(100 * fraction))
        _run(command, 1800, cancel_event, extraction_progress)
        if not os.path.isfile(temp) or os.path.getsize(temp) == 0:
            raise RuntimeError('The embedded subtitle was empty.')
        parsed = pysubs2.load(temp, encoding='utf-8-sig')
        if not parsed.events:
            raise RuntimeError('The embedded subtitle had no readable lines.')
        os.replace(temp, output)
        if progress_callback:
            progress_callback(100, 'English subtitle ready.', '')
        return output
    finally:
        if os.path.exists(temp):
            os.remove(temp)
