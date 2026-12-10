"""Remember the exact subtitle Kodi was asked to display for a media file."""
import hashlib
import json
import os
import re
import tempfile

MAX_BYTES = 16 * 1024 * 1024


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _folder(profile, video):
    if not video or ('://' in video and video.partition(':')[0].lower() not in ('smb', 'nfs', 'file')):
        return None
    try:
        stat = os.stat(video)
        size, modified = stat.st_size, int(stat.st_mtime)
    except OSError:
        try:
            import xbmcvfs
            stat = xbmcvfs.Stat(video)
            size, modified = stat.st_size(), int(stat.st_mtime())
        except (ImportError, AttributeError, OSError, RuntimeError, ValueError):
            return None
    if size <= 0 or modified <= 0:
        return None
    key = json.dumps([video, size, modified]).encode()
    return os.path.join(profile, 'playback_choices', _digest(key))


def _marker(folder, request):
    name = 'last' if not request else _digest(json.dumps(list(request)).encode())
    return os.path.join(folder, name + '.json')


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _read_subtitle(path):
    try:
        with open(path, 'rb') as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        import xbmcvfs
        handle = xbmcvfs.File(path)
        try:
            data = bytes(handle.readBytes(MAX_BYTES + 1))
        finally:
            handle.close()
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError('Invalid subtitle size')
    return data


def remember(profile, video, subtitle, request=None):
    folder = _folder(profile, video)
    ext = os.path.splitext(subtitle)[1].lower()
    if not folder or not re.fullmatch(r'\.(srt|ass|ssa|vtt|sub|smi)', ext):
        return
    data = _read_subtitle(subtitle)
    checksum = _digest(data)
    # A different pair can overwrite the original .dual.ass at any time.
    name = 'Subtitle Suite' + ('.dual' if subtitle.lower().endswith('.dual.ass') else '') + ext
    output = os.path.join(folder, checksum, name)
    if os.path.normpath(subtitle) != os.path.normpath(output):
        _write(output, data)
    record = json.dumps([checksum, name]).encode()
    if request:
        _write(_marker(folder, request), record)
    _write(_marker(folder, None), record)


def lookup(profile, video, request=None):
    folder = _folder(profile, video)
    if not folder:
        return None
    try:
        with open(_marker(folder, request), encoding='utf-8') as handle:
            checksum, name = json.load(handle)
        if not (re.fullmatch(r'[a-f0-9]{64}', checksum) and
                re.fullmatch(r'Subtitle Suite(?:\.dual)?\.(srt|ass|ssa|vtt|sub|smi)', name)):
            return None
        path = os.path.join(folder, checksum, name)
        with open(path, 'rb') as handle:
            data = handle.read(MAX_BYTES + 1)
        if 0 < len(data) <= MAX_BYTES and _digest(data) == checksum:
            return path
    except (OSError, ValueError, TypeError):
        pass
    return None
