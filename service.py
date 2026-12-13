# -*- coding: utf-8 -*-

import os
import re
import sys
import json
import hashlib
import difflib
from functools import lru_cache
import time
INTERPRETER_STARTED_AT = time.monotonic()
import zipfile
import xbmc
import xbmcaddon
import xbmcgui,xbmcplugin
import xbmcvfs
import shutil

import uuid

from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote

mergesubs = None
smartsync = None
get_enabled_subtitle_providers = None
ProviderAuthError = Exception
ProviderRequestError = Exception
DownloadPickerDialog = None
# TODO: LuckyPreviewDialog is a planned feature; luckypreview.py does not exist yet.
LuckyPreviewDialog = None

__addon__ = xbmcaddon.Addon()
__author__     = __addon__.getAddonInfo('author')
__scriptid__   = __addon__.getAddonInfo('id')
__scriptname__ = __addon__.getAddonInfo('name')
__version__    = __addon__.getAddonInfo('version')
__language__   = __addon__.getLocalizedString
LEGACY_ADDON_IDS = ['service.subtitles.dualsubtitles']
LEGACY_PROFILE_MIGRATION_SETTING = 'legacy_profile_migrated_from'

LANGUAGE_CODE_REGEX = re.compile(r'\(([a-z]{2,3}(?:-[a-z0-9]{2,8})?)\)\s*$', re.IGNORECASE)
LANGUAGE_SUFFIX_REGEX = re.compile(r'[._-]([a-z]{2,3}(?:-[a-z0-9]{2,8})?)$', re.IGNORECASE)
LANGUAGE_TOKEN_REGEX = re.compile(r'[._\-\s\[\]\(\)]+')
NOTIFY_INFO = getattr(xbmcgui, 'NOTIFICATION_INFO', '')
NOTIFY_WARNING = getattr(xbmcgui, 'NOTIFICATION_WARNING', '')
NOTIFY_ERROR = getattr(xbmcgui, 'NOTIFICATION_ERROR', '')
LOG_DEBUG = getattr(xbmc, 'LOGDEBUG', 0)
LOG_INFO = getattr(xbmc, 'LOGINFO', getattr(xbmc, 'LOGNOTICE', 1))
LOG_WARNING = getattr(xbmc, 'LOGWARNING', 2)
LOG_ERROR = getattr(xbmc, 'LOGERROR', 4)
OPENAI_CHAT_ENDPOINT = 'https://api.openai.com/v1/chat/completions'
DOWNLOAD_TIMEOUT_SECONDS = 45
MAX_MANUAL_ZIP_SUBTITLE_BYTES = 8 * 1024 * 1024
# Keep AI translation stable by using conservative request sizing/timeouts.
# These are intentionally not user-configurable in addon settings.
OPENAI_TRANSLATION_BATCH_SIZE = 30
OPENAI_TRANSLATION_MAX_SOURCE_CHARACTERS = 4000
OPENAI_REQUEST_TIMEOUT_SECONDS = 90
OPENAI_MAX_REQUEST_ATTEMPTS = 3
OPENAI_RETRY_DELAYS_SECONDS = (2, 5)
OPENAI_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
FENCED_JSON_REGEX = re.compile(r'^```(?:json)?\s*(.*?)\s*```$', re.DOTALL)
# Language code data lives in resources/lib/languages.py — imported below.
from resources.lib.languages import (
  ISO3_TO_ISO2 as ISO3_TO_ISO2_LANGUAGE_CODES,
  LANGUAGE_CODE_ALIASES,
  KNOWN_LANGUAGE_CODES as KNOWN_SUBTITLE_LANGUAGE_CODES,
)
from resources.lib import playback_choice
from resources.lib.subtitle_search import clean_filename_title, hash_video_blocks, search_cache_key
from resources.lib.file_safety import copy_and_replace_atomically, same_directory_temp_path
from resources.lib.background_jobs import CancellableJob, JobCancelled
from resources.lib.smartsync_progress import SmartSyncProgress
from resources.lib.lucky_pipeline import LuckyDeadline, lucky_decision_steps
from resources.lib.translation_validation import (
  TranslationValidationError, TranslationRequestError,
  translate_block_with_one_retry, validate_translation_block,
)
from resources.lib.translation_checkpoint import TranslationCheckpoint
from resources.lib.translation_prompt import _build_translation_prompt
from resources.lib.translation_batches import _split_translation_lines
from resources.lib.translation_progress import TranslationRequestProgress
from resources.lib.subtitle_pair_picker import subtitle_matches_video, build_subtitle_pairs, build_choice_labels
DOWNLOAD_PROVIDER_WARNING_SHOWN = {}
DOWNLOAD_PROVIDER_RUNTIME_DISABLED = {}
OPENAI_RESPONSE_FORMAT_SUPPORTED = None
ACTIVE_LUCKY_REQUEST = None
LUCKY_FLOW_ACTIVE = False
TIMING_LOGGING_ENABLED = None
FIRST_MENU_ITEM_REPORTED = False
CHARDET_MODULE = None
CHARDET_LOAD_ATTEMPTED = False
CHARSET_NORMALIZER_FROM_BYTES = None
CHARSET_NORMALIZER_LOAD_ATTEMPTED = False
ACTION_VIDEO_CONTEXT = None
ENCODING_SAMPLE_BYTES = 65536
LUCKY_TIMEOUT_TOKEN = '__lucky_timeout__'
SYNC_TIER_PRIORITY = {
  'unknown': 0,
  'likely': 1,
  'exact': 2,
}
RELEASE_SOURCE_GROUPS = {
  'web': set(['web', 'webdl', 'webrip', 'webcap', 'webdlrip']),
  'bluray': set(['bluray', 'bdrip', 'brrip', 'bdrip', 'bdremux', 'remux', 'uhdbluray', 'uhdbdrip']),
  'dvd': set(['dvd', 'dvdrip', 'dvdscr', 'dvd5', 'dvd9']),
  'hdtv': set(['hdtv', 'pdtv']),
}
RELEASE_CODEC_GROUPS = {
  'h264': set(['x264', 'h264', '264', 'avc']),
  'h265': set(['x265', 'h265', '265', 'hevc']),
  'av1': set(['av1']),
  'xvid': set(['xvid', 'divx']),
}
RELEASE_HDR_GROUPS = {
  'hdr': set(['hdr', 'hdr10', 'hdr10plus', 'dv', 'dovi', 'dolbyvision', 'vision']),
  'sdr': set(['sdr', '8bit']),
}
RELEASE_AUDIO_TOKENS = set([
  'dts', 'dtshd', 'aac', 'ac3', 'dd', 'ddp', 'ddp5', 'dd5', 'atmos', 'truehd', 'eac3'
])
RELEASE_NOISE_TOKENS = set([
  'the', 'and', 'for', 'sub', 'subs', 'subtitle', 'subtitles', 'srt', 'proper', 'repack'
])
DOWNLOAD_PROVIDER_COLORS = {
  'opensubtitles': 'springgreen',
  'podnadpisi': 'orange',
  'subdl': 'deepskyblue',
  'bsplayer': 'gold',
}
LANGUAGE_FLAG_EMOJI = {
  'en': u'\U0001F1EC\U0001F1E7',
  'nl': u'\U0001F1F3\U0001F1F1',
  'ru': u'\U0001F1F7\U0001F1FA',
  'de': u'\U0001F1E9\U0001F1EA',
  'fr': u'\U0001F1EB\U0001F1F7',
  'es': u'\U0001F1EA\U0001F1F8',
  'it': u'\U0001F1EE\U0001F1F9',
  'pt': u'\U0001F1F5\U0001F1F9',
  'ja': u'\U0001F1EF\U0001F1F5',
  'ko': u'\U0001F1F0\U0001F1F7',
  'zh': u'\U0001F1E8\U0001F1F3',
  'ar': u'\U0001F1F8\U0001F1E6',
  'tr': u'\U0001F1F9\U0001F1F7',
  'sv': u'\U0001F1F8\U0001F1EA',
  'no': u'\U0001F1F3\U0001F1F4',
  'da': u'\U0001F1E9\U0001F1F0',
  'fi': u'\U0001F1EB\U0001F1EE',
  'pl': u'\U0001F1F5\U0001F1F1',
  'uk': u'\U0001F1FA\U0001F1E6',
}

translatePath = xbmcvfs.translatePath

__cwd__        = translatePath(__addon__.getAddonInfo('path'))

__resource__   = translatePath(os.path.join(__cwd__, 'resources', 'lib'))

__profile__    = translatePath(__addon__.getAddonInfo('profile'))

def _bootstrap_log(message, level=LOG_INFO):
  try:
    xbmc.log('[%s] %s' % (__scriptid__, message), level)
  except Exception:
    pass

def _listdir_safe(path):
  try:
    return xbmcvfs.listdir(path)
  except Exception:
    return ([], [])

def _copy_tree(src, dst):
  if not xbmcvfs.exists(dst):
    xbmcvfs.mkdirs(dst)

  directories, files = _listdir_safe(src)
  for file_name in files:
    source_file = os.path.join(src, file_name)
    destination_file = os.path.join(dst, file_name)
    if not xbmcvfs.copy(source_file, destination_file):
      raise IOError('copy failed: %s' % (source_file))

  for directory in directories:
    if directory.lower() == 'temp':
      continue
    _copy_tree(os.path.join(src, directory), os.path.join(dst, directory))

def _migrate_legacy_profile_if_needed():
  if __scriptid__ in LEGACY_ADDON_IDS:
    return

  migration_marker = __addon__.getSetting(LEGACY_PROFILE_MIGRATION_SETTING)
  if migration_marker:
    return

  if xbmcvfs.exists(os.path.join(__profile__, 'settings.xml')):
    return

  profile_root = os.path.dirname(os.path.normpath(__profile__))
  for legacy_addon_id in LEGACY_ADDON_IDS:
    legacy_profile_path = os.path.join(profile_root, legacy_addon_id)
    legacy_settings_path = os.path.join(legacy_profile_path, 'settings.xml')
    if not xbmcvfs.exists(legacy_settings_path):
      continue

    try:
      xbmcvfs.mkdirs(__profile__)
      _copy_tree(legacy_profile_path, __profile__)
      __addon__.setSetting(LEGACY_PROFILE_MIGRATION_SETTING, legacy_addon_id)
      _bootstrap_log('migrated profile settings from %s' % (legacy_addon_id), LOG_INFO)
      return
    except Exception as error:
      _bootstrap_log('profile migration failed from %s: %s' % (legacy_addon_id, error), LOG_WARNING)

_migrate_legacy_profile_if_needed()

__temp__       = translatePath(os.path.join(__profile__, 'temp', ''))

__media__      = translatePath(os.path.join(__cwd__, 'resources', 'media'))

__flags__      = translatePath(os.path.join(__media__, 'flags'))

__syncicons__  = translatePath(os.path.join(__media__, 'sync'))

DOWNLOAD_PICKER_XML = 'DualSubtitlesDownloadPicker.xml'
LUCKY_PREVIEW_XML = 'DualSubtitlesLuckyPreview.xml'

__msg_box__       = xbmcgui.Dialog()

__subtitlepath__  = translatePath("special://subtitles")
if __subtitlepath__ is None:
  __subtitlepath__ = ""

RUNTIME_BOOTSTRAPPED = False

def _ensure_runtime_bootstrap():
  global RUNTIME_BOOTSTRAPPED
  global mergesubs
  global smartsync
  global get_enabled_subtitle_providers
  global ProviderAuthError
  global ProviderRequestError
  global DownloadPickerDialog

  if RUNTIME_BOOTSTRAPPED:
    return

  if __resource__ not in sys.path:
    sys.path.append(__resource__)

  from resources.lib.dualsubs import mergesubs as dualsubs_mergesubs
  from resources.lib import smartsync as smartsync_module
  from resources.lib.providers.registry import (
    get_enabled_subtitle_providers as provider_registry,
    ProviderAuthError as provider_auth_error,
    ProviderRequestError as provider_request_error,
  )

  try:
    from resources.lib.downloadpicker import DownloadPickerDialog as download_picker_dialog
  except Exception:
    download_picker_dialog = None

  if xbmcvfs.exists(__temp__):
    try:
      shutil.rmtree(__temp__)
    except Exception as exc:
      _log('runtime bootstrap temp cleanup failed for %s (%s); continuing' % (__temp__, exc), LOG_WARNING)
  xbmcvfs.mkdirs(__temp__)

  mergesubs = dualsubs_mergesubs
  smartsync = smartsync_module
  get_enabled_subtitle_providers = provider_registry
  ProviderAuthError = provider_auth_error
  ProviderRequestError = provider_request_error
  DownloadPickerDialog = download_picker_dialog
  RUNTIME_BOOTSTRAPPED = True

# Make sure the manual search button is disabled
try:
  if xbmc.getCondVisibility("Window.IsActive(subtitlesearch)"):
      window = xbmcgui.Window(10153)
      window.getControl(160).setEnableCondition('!String.IsEqual(Control.GetLabel(100),"{}")'.format(__scriptname__))
except Exception:
  window = ''

MAIN_MENU_ACTIONS = (
  ('downloadmanual', 33162),
  ('ifeelluckysingle', 33274),
  ('ifeelluckydual', 33275),
  ('browsedual', 33004),
  ('changepair', 33313),
  ('smartsyncmanual', 33120),
  ('translatemanual', 33121),
  ('restorebackup', 33150),
)

def _main_action_usage_path():
  return os.path.join(__profile__, 'main_menu_action_usage.json')

def _load_main_action_usage():
  try:
    with open(_main_action_usage_path(), 'r') as handle:
      usage = json.load(handle)
    if not isinstance(usage, dict):
      return {}
    return {
      action: max(0, int(usage.get(action, 0)))
      for action, _label_id in MAIN_MENU_ACTIONS
    }
  except Exception:
    return {}

def _remember_main_action(action):
  """Count a chosen menu action so frequently used actions can move up."""
  if action not in [item[0] for item in MAIN_MENU_ACTIONS]:
    return
  try:
    xbmcvfs.mkdirs(__profile__)
    usage = _load_main_action_usage()
    usage[action] = usage.get(action, 0) + 1
    with open(_main_action_usage_path(), 'w') as handle:
      json.dump(usage, handle, sort_keys=True)
  except Exception as exc:
    _log('could not save main menu action usage (%s)' % (exc), LOG_DEBUG)

def AddItem(name, url, action_name=''):
  global FIRST_MENU_ITEM_REPORTED
  listitem = xbmcgui.ListItem(label="", label2=name)
  listitem.setProperty("sync", "false")
  listitem.setProperty("hearing_imp", "false")
  if action_name:
    settings_url = "plugin://%s/?action=settings" % (__scriptid__)
    listitem.addContextMenuItems([
      (__language__(33008), 'RunPlugin(%s)' % (settings_url)),
    ])
  xbmcplugin.addDirectoryItem(handle=int(sys.argv[1]), url=url, listitem=listitem, isFolder=False)
  if not FIRST_MENU_ITEM_REPORTED:
    FIRST_MENU_ITEM_REPORTED = True
    _log_timing('interpreter_start_to_first_menu_item', INTERPRETER_STARTED_AT)

def Search():
  menu_started_at = time.monotonic()
  try:
    usage = _load_main_action_usage()
    actions = list(enumerate(MAIN_MENU_ACTIONS))
    actions.sort(key=lambda item: (-usage.get(item[1][0], 0), item[0]))
    for _original_index, (action, label_id) in actions:
      AddItem(
        __language__(label_id),
        "plugin://%s/?action=%s" % (__scriptid__, action),
        action,
      )
  finally:
    _log_timing('menu_build', menu_started_at)

def get_params(string=""):
  """Parse the Kodi plugin URL query string into a flat key→value dict."""
  paramstring = string if string else (sys.argv[2] if len(sys.argv) > 2 else "")
  paramstring = paramstring.lstrip('?')
  parsed = parse_qs(paramstring, keep_blank_values=False)
  # parse_qs returns lists; unwrap to single values for backwards compatibility.
  return {k: v[0] for k, v in parsed.items() if v}

params = get_params()

def _read_binary_file(path):
  file_handle = None
  try:
    file_handle = xbmcvfs.File(path)
    return file_handle.read()
  finally:
    try:
      if file_handle:
        file_handle.close()
    except Exception:
      pass

def _write_text_file(path, text):
  directory = os.path.dirname(path)
  if directory:
    try:
      xbmcvfs.mkdirs(directory)
    except Exception:
      pass

  file_handle = None
  try:
    file_handle = xbmcvfs.File(path, 'w')
    file_handle.write(_as_text(text))
    return True
  finally:
    try:
      if file_handle:
        file_handle.close()
    except Exception:
      pass

def unzip(zip_path, exts):
  exts = set([_as_text(ext).lower() for ext in exts or [] if _as_text(ext).strip()])
  local_zip_path = os.path.join(__temp__, '%s.zip' % (str(uuid.uuid4())))

  try:
    if not xbmcvfs.copy(zip_path, local_zip_path):
      raise RuntimeError('copy zip to temp failed')

    with zipfile.ZipFile(local_zip_path, 'r') as archive:
      for member in archive.infolist():
        member_name = _as_text(getattr(member, 'filename', '')).replace('\\', '/').strip()
        if not member_name or member.is_dir():
          continue

        base_name = os.path.basename(member_name)
        if not base_name:
          continue
        if os.path.splitext(base_name)[1].lower() not in exts:
          continue
        if int(getattr(member, 'file_size', 0) or 0) > MAX_MANUAL_ZIP_SUBTITLE_BYTES:
          _log('zip member skipped because it exceeds size limit: %s (%s bytes)' % (member_name, getattr(member, 'file_size', 0)), LOG_WARNING)
          continue

        target_path = os.path.join(__temp__, '%s-%s' % (str(uuid.uuid4()), base_name))
        with archive.open(member, 'r') as source_handle:
          payload = source_handle.read()
        if len(payload) > MAX_MANUAL_ZIP_SUBTITLE_BYTES:
          _log('zip member skipped after read because it exceeds size limit: %s (%s bytes)' % (member_name, len(payload)), LOG_WARNING)
          continue
        with open(target_path, 'wb') as target_handle:
          target_handle.write(payload)
        return target_path
  except Exception as exc:
    _log('zip extraction failed for %s (%s)' % (zip_path, exc), LOG_WARNING)
  finally:
    try:
      if xbmcvfs.exists(local_zip_path):
        xbmcvfs.delete(local_zip_path)
    except Exception:
      pass

  _notify(__language__(33007), NOTIFY_WARNING)
  return None

def Download(filename):
  listitem = xbmcgui.ListItem(label=filename)
  return xbmcplugin.addDirectoryItem(handle=int(sys.argv[1]), url=filename, listitem=listitem, isFolder=False)

def _apply_subtitle_to_player_now(subtitle_path):
  path = _as_text(subtitle_path).strip()
  if not path:
    return False
  try:
    player = xbmc.Player()
    if not player.isPlayingVideo():
      return False
    try:
      player.showSubtitles(True)
    except Exception:
      pass
    player.setSubtitles(path)
    return True
  except Exception as exc:
    _log('setSubtitles failed for %s (%s)' % (path, exc), LOG_WARNING)
    return False

def _activate_subtitle_for_playback(subtitle_path, register_download_item=True):
  # Kodi's subtitle dialog activates the result when the plugin request ends.
  # A direct action has no download callback and must load the file itself.
  loaded = register_download_item and int(sys.argv[1]) >= 0 and Download(subtitle_path)
  if not loaded:
    loaded = _apply_subtitle_to_player_now(subtitle_path)
  if loaded:
    try:
      video = _current_video_file_path()
      if video and xbmc.Player().getPlayingFile() == video:
        playback_choice.remember(__profile__, video, subtitle_path, ACTIVE_LUCKY_REQUEST)
    except Exception as exc:
      _log('could not remember playback subtitles: %s' % exc, LOG_WARNING)
  return loaded

def _equal_text(setting_value, message_id):
  return setting_value == str(message_id) or setting_value == __language__(message_id)

def _notify(message, icon=NOTIFY_INFO, timeout=4000):
  try:
    __msg_box__.notification(__scriptname__, message, icon, timeout)
  except Exception:
    try:
      xbmc.executebuiltin(u'Notification(%s,%s)' % (__scriptname__, message))
    except Exception:
      pass

def _log(message, level=LOG_INFO):
  try:
    xbmc.log('[%s] %s' % (__scriptid__, message), level)
  except Exception:
    pass

def _is_timing_logging_enabled():
  global TIMING_LOGGING_ENABLED
  if TIMING_LOGGING_ENABLED is None:
    try:
      TIMING_LOGGING_ENABLED = __addon__.getSetting('log_timings') == 'true'
    except Exception:
      TIMING_LOGGING_ENABLED = False
  return TIMING_LOGGING_ENABLED

def _log_timing(event, started_at, details=''):
  if not _is_timing_logging_enabled():
    return
  elapsed_ms = (time.monotonic() - started_at) * 1000.0
  suffix = (' %s' % (details)) if details else ''
  _log('timing event=%s elapsed_ms=%.1f%s' % (event, elapsed_ms, suffix), LOG_DEBUG)

def _close_subtitle_overlay_dialogs():
  # Close subtitle/search/settings overlays so feedback appears on top of video.
  commands = [
    'Dialog.Close(subtitlesearch,true)',
    'Dialog.Close(DialogSubtitles.xml,true)',
    'Dialog.Close(subtitlesettings,true)',
    'Dialog.Close(videoosd,true)',
    'Dialog.Close(DialogSettings.xml,true)',
  ]
  for command in commands:
    try:
      xbmc.executebuiltin(command)
    except Exception:
      pass

def _show_manual_smartsync_completion(success, synced_count=0, partial_failure=False):
  _close_subtitle_overlay_dialogs()
  try:
    xbmc.executebuiltin('Dialog.Close(all,true)')
  except Exception:
    pass
  xbmc.sleep(120)

  if partial_failure:
    message = 'Timing fixed for the first subtitle, but failed on the second subtitle.'
  elif success and synced_count > 1:
    message = __language__(33142)
  elif success:
    message = __language__(33140)
  else:
    message = __language__(33109)

  try:
    __msg_box__.ok(__scriptname__, message)
  except Exception:
    _notify(message, NOTIFY_INFO if success else NOTIFY_WARNING, timeout=5000)

def _is_disallowed_browse_path(path):
  if not path:
    return True

  lower = path.lower()
  return lower.startswith('plugin://') or lower.startswith('pvr://')

def _is_stream_playback_path(path):
  lower = _as_text(path).strip().lower()
  if not lower:
    return False
  return (
    lower.startswith('http://')
    or lower.startswith('https://')
    or lower.startswith('rtmp://')
    or lower.startswith('rtsp://')
  )

def _sanitize_stream_video_basename(value):
  name = _as_text(value).strip()
  if not name:
    return 'StreamVideo'
  name = name.split('?', 1)[0]
  name = name.split('#', 1)[0]
  name = re.sub(r'[<>:"/\\|?*]+', ' ', name)
  name = re.sub(r'\s+', ' ', name).strip().strip('.')
  return name or 'StreamVideo'

def _normalize_video_basename(value, fallback=''):
  name = _as_text(value).strip()
  if not name:
    return fallback
  try:
    name = unquote(name)
  except Exception:
    pass
  name = re.sub(r'\s+', ' ', name).strip()
  name = name.rstrip(' .')
  return name or fallback

def _exists_dir(path):
  try:
    if xbmcvfs.exists(path):
      return True
  except Exception:
    pass

  if path and not path.endswith('/'):
    try:
      if xbmcvfs.exists(path + '/'):
        return True
    except Exception:
      pass

  return False

def _is_usable_browse_dir(path):
  if not path:
    return False

  if _is_disallowed_browse_path(path):
    return False

  return _exists_dir(path)

def _get_start_folder_priority():
  setting = __addon__.getSetting('start_folder_priority')
  if _equal_text(setting, 33034):
    return 'last_used_first'
  return 'video_first'

def _get_no_match_behavior():
  setting = __addon__.getSetting('no_match_behavior')
  if _equal_text(setting, 33023):
    return 'first_only'
  if _equal_text(setting, 33024):
    return 'stop'
  return 'manual_both'

def _get_partial_match_behavior():
  setting = __addon__.getSetting('partial_match_behavior')
  if _equal_text(setting, 33026):
    return 'auto_use'
  if _equal_text(setting, 33027):
    return 'manual_both'
  return 'ask'

def _get_match_strictness():
  setting = __addon__.getSetting('match_strictness')
  if _equal_text(setting, 33031):
    return 'relaxed'
  return 'strict'

def _is_second_subtitle_required():
  return __addon__.getSetting('second_subtitle_required') == 'true'

class VideoContext(object):
  """Action-scoped playback data and inexpensive derived caches."""

  def __init__(self, video_path, video_dir, video_basename):
    self.video_path = video_path
    self.video_dir = video_dir
    self.video_basename = video_basename
    self.directory_listings = {}
    self.subtitle_files = {}
    self.file_hash = None
    self.file_size = None
    self.metadata = None
    self.filename_language_codes = {}
    self.subtitle_samples = {}
    self.provider_search_results = {}

  def list_srt_files(self, folder_path, include_generated=True):
    if not folder_path:
      return []
    if folder_path not in self.directory_listings:
      try:
        self.directory_listings[folder_path] = xbmcvfs.listdir(folder_path)[1]
      except Exception:
        self.directory_listings[folder_path] = []
    cache_key = (folder_path, bool(include_generated))
    if cache_key not in self.subtitle_files:
      candidates = []
      for file_name in self.directory_listings[folder_path]:
        if not file_name.lower().endswith('.srt'):
          continue
        full_path = os.path.join(folder_path, file_name)
        if not include_generated and _is_generated_subtitle_name(full_path):
          continue
        candidates.append(full_path)
      candidates.sort(key=lambda item: os.path.basename(item).lower())
      self.subtitle_files[cache_key] = candidates
    return list(self.subtitle_files[cache_key])

  def list_directory_files(self, folder_path):
    if not folder_path:
      return []
    if folder_path not in self.directory_listings:
      try:
        self.directory_listings[folder_path] = xbmcvfs.listdir(folder_path)[1]
      except Exception:
        self.directory_listings[folder_path] = []
    return list(self.directory_listings[folder_path])

  def read_subtitle_sample(self, path, max_read, binary=False):
    cache_key = (path, int(max_read), binary)
    if cache_key not in self.subtitle_samples:
      raw = None
      file_handle = None
      try:
        file_handle = xbmcvfs.File(path)
        raw = bytes(file_handle.readBytes(max_read)) if binary else file_handle.read(max_read)
      except Exception:
        raw = None
      finally:
        try:
          if file_handle:
            file_handle.close()
        except Exception:
          pass
      self.subtitle_samples[cache_key] = raw
    return self.subtitle_samples[cache_key]


def _build_action_video_context():
  try:
    video_file = xbmc.Player().getPlayingFile()
  except Exception:
    video_file = ''

  if not video_file:
    return VideoContext('', '', '')

  if _is_disallowed_browse_path(video_file):
    return VideoContext('', '', '')

  video_name = os.path.splitext(os.path.basename(video_file))[0]
  try:
    # Streaming sources often contain URL-encoded names (%20 etc.); decode before matching.
    video_name = unquote(video_name)
  except Exception:
    pass
  video_name = _normalize_video_basename(_sanitize_stream_video_basename(video_name), fallback='StreamVideo')

  if _is_stream_playback_path(video_file):
    stream_work_dir = os.path.join(__profile__, 'StreamSubtitles')
    try:
      xbmcvfs.mkdirs(stream_work_dir)
    except Exception:
      pass
    if _is_usable_browse_dir(stream_work_dir):
      _log('stream playback context: using local subtitle work dir=%s' % (stream_work_dir), LOG_INFO)
      return VideoContext(video_file, stream_work_dir, video_name)
    return VideoContext(video_file, '', '')

  video_dir = os.path.dirname(video_file)
  if not _is_usable_browse_dir(video_dir):
    return VideoContext(video_file, '', '')

  return VideoContext(video_file, video_dir, video_name)


def _get_action_video_context():
  global ACTION_VIDEO_CONTEXT
  if ACTION_VIDEO_CONTEXT is None:
    ACTION_VIDEO_CONTEXT = _build_action_video_context()
  return ACTION_VIDEO_CONTEXT


def _current_video_context():
  context = _get_action_video_context()
  return context.video_dir, context.video_basename

def _current_video_file_path():
  return _get_action_video_context().video_path

def _compute_file_hash_and_size(file_path):
  action_context = _get_action_video_context()
  if file_path and file_path == action_context.video_path and action_context.file_hash is not None:
    return action_context.file_hash, action_context.file_size
  if not file_path:
    return '', 0
  if file_path.startswith('plugin://'):
    result = ('', 0)
    if file_path == action_context.video_path:
      action_context.file_hash, action_context.file_size = result
    return result
  chunk_size = 65536

  try:
    vfs_file = xbmcvfs.File(file_path)
    try:
      file_size = int(vfs_file.size())
      if file_size <= 0:
        result = ('', 0)
        if file_path == action_context.video_path:
          action_context.file_hash, action_context.file_size = result
        return result
      if file_size < (chunk_size * 2):
        result = ('', file_size)
        if file_path == action_context.video_path:
          action_context.file_hash, action_context.file_size = result
        return result

      first = vfs_file.readBytes(chunk_size)
      tail_position = file_size - chunk_size
      if vfs_file.seek(tail_position, os.SEEK_SET) != tail_position:
        raise ValueError('Video file does not support seeking')
      last = vfs_file.readBytes(chunk_size)
      result = hash_video_blocks(file_size, first, last), file_size
      if file_path == action_context.video_path:
        action_context.file_hash, action_context.file_size = result
      return result
    finally:
      try:
        vfs_file.close()
      except Exception:
        pass
  except Exception:
    pass

  try:
    file_size = int(os.path.getsize(file_path))
  except Exception:
    result = ('', 0)
    if file_path == action_context.video_path:
      action_context.file_hash, action_context.file_size = result
    return result

  if file_size <= 0:
    result = ('', 0)
    if file_path == action_context.video_path:
      action_context.file_hash, action_context.file_size = result
    return result
  if file_size < (chunk_size * 2):
    result = ('', file_size)
    if file_path == action_context.video_path:
      action_context.file_hash, action_context.file_size = result
    return result

  try:
    with open(file_path, 'rb') as file_handle:
      first = file_handle.read(chunk_size)
      file_handle.seek(file_size - chunk_size, os.SEEK_SET)
      last = file_handle.read(chunk_size)
    result = hash_video_blocks(file_size, first, last), file_size
    if file_path == action_context.video_path:
      action_context.file_hash, action_context.file_size = result
    return result
  except Exception:
    result = ('', file_size)
    if file_path == action_context.video_path:
      action_context.file_hash, action_context.file_size = result
    return result

def _normalize_imdb_id(value):
  imdb_id = _as_text(value).strip()
  if not imdb_id:
    return ''
  imdb_id = imdb_id.lower()
  if imdb_id.startswith('tt') and imdb_id[2:].isdigit():
    digits = imdb_id[2:]
    # IMDb title ids are effectively 7+ digits; reject short/non-standard ids from scrapers.
    if len(digits) < 7 or len(digits) > 10:
      return ''
    return 'tt%s' % (digits)
  digits = imdb_id if imdb_id.isdigit() else ''
  if digits:
    if len(digits) < 7 or len(digits) > 10:
      return ''
    return 'tt%s' % (digits)
  return ''

def _current_video_metadata():
  action_context = _get_action_video_context()
  if action_context.metadata is not None:
    return dict(action_context.metadata)
  metadata = {
    'imdb_id': '',
    'parent_imdb_id': '',
    'title': '',
    'tvshow_title': '',
    'original_title': '',
    'season': '',
    'episode': '',
    'year': '',
    'genre': '',
    'plot': '',
    'cast': [],
  }

  player = xbmc.Player()
  try:
    if not player.isPlayingVideo():
      action_context.metadata = metadata
      return dict(metadata)
  except Exception:
    pass

  try:
    tag = player.getVideoInfoTag()
  except Exception:
    tag = None

  if tag:
    try:
      metadata['imdb_id'] = _normalize_imdb_id(tag.getUniqueID('imdb'))
    except Exception:
      pass
    try:
      metadata['title'] = _as_text(tag.getTitle()).strip()
    except Exception:
      pass
    try:
      metadata['tvshow_title'] = _as_text(tag.getTVShowTitle()).strip()
    except Exception:
      pass
    try:
      metadata['year'] = _as_text(tag.getYear()).strip()
    except Exception:
      pass
    try:
      genres = tag.getGenres()
    except Exception:
      try:
        genres = tag.getGenre()
      except Exception:
        genres = ''
    if isinstance(genres, (list, tuple)):
      metadata['genre'] = ', '.join([_as_text(item).strip() for item in genres if _as_text(item).strip()])
    else:
      metadata['genre'] = _as_text(genres).strip()
    try:
      metadata['plot'] = _as_text(tag.getPlot()).strip()
    except Exception:
      pass
    try:
      cast = tag.getCast() or []
    except Exception:
      cast = []
    for item in cast[:5]:
      if isinstance(item, dict):
        name = item.get('name', '')
      else:
        name = getattr(item, 'name', item)
      name = _as_text(name).strip()
      if name:
        metadata['cast'].append(name)

  if tag:
    if not metadata['imdb_id']:
      try:
        value = _as_text(tag.getIMDBNumber()).strip()
        if value.lower().startswith('tt'):
          metadata['imdb_id'] = _normalize_imdb_id(value)
      except Exception:
        pass
    try:
      metadata['original_title'] = _as_text(tag.getOriginalTitle()).strip()
    except Exception:
      pass
    for key, method in [('season', 'getSeason'), ('episode', 'getEpisode')]:
      try:
        number = int(getattr(tag, method)())
        if number >= 0:
          metadata[key] = str(number).zfill(2)
      except Exception:
        pass

  for key, label in [('season', 'Season'), ('episode', 'Episode'),
                     ('original_title', 'OriginalTitle'), ('year', 'Year')]:
    if not metadata[key]:
      try:
        value = _as_text(xbmc.getInfoLabel('VideoPlayer.' + label)).strip()
        if key in ['season', 'episode']:
          value = str(int(value)).zfill(2) if value.isdigit() else ''
        metadata[key] = value
      except Exception:
        pass

  if not metadata['imdb_id']:
    try:
      value = _as_text(xbmc.getInfoLabel('VideoPlayer.IMDBNumber')).strip()
      metadata['imdb_id'] = _normalize_imdb_id(value) if value.lower().startswith('tt') else ''
    except Exception:
      pass
  if not metadata['title']:
    try:
      metadata['title'] = _as_text(xbmc.getInfoLabel('VideoPlayer.Title')).strip()
    except Exception:
      pass
  if not metadata['tvshow_title']:
    try:
      metadata['tvshow_title'] = _as_text(xbmc.getInfoLabel('VideoPlayer.TVShowTitle')).strip()
    except Exception:
      pass
  if tag and metadata['season'] and metadata['episode']:
    try:
      episode_id = tag.getDbId()
      if episode_id > 0:
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'VideoLibrary.GetEpisodeDetails',
                   'params': {'episodeid': episode_id, 'properties': ['tvshowid']}}
        details = json.loads(xbmc.executeJSONRPC(json.dumps(request)))['result']['episodedetails']
        request['method'] = 'VideoLibrary.GetTVShowDetails'
        request['params'] = {'tvshowid': details['tvshowid'], 'properties': ['uniqueid']}
        show = json.loads(xbmc.executeJSONRPC(json.dumps(request)))['result']['tvshowdetails']
        metadata['parent_imdb_id'] = _normalize_imdb_id(show.get('uniqueid', {}).get('imdb'))
    except (AttributeError, TypeError, ValueError, KeyError, RuntimeError):
      pass

  action_context.metadata = metadata
  return dict(metadata)

def _resolve_start_dir(video_dir):
  last_used = __addon__.getSetting('last_used_subtitle_dir')
  if _get_start_folder_priority() == 'last_used_first':
    candidates = [last_used, video_dir, __subtitlepath__]
  else:
    candidates = [video_dir, last_used, __subtitlepath__]

  for candidate in candidates:
    if _is_usable_browse_dir(candidate):
      return candidate
  return ''

def _parse_language_code(setting_id):
  language_value = __addon__.getSetting(setting_id)
  if not language_value or language_value == 'Disabled':
    return None

  match = LANGUAGE_CODE_REGEX.search(language_value)
  if match is not None:
    normalized = _canonicalize_language_code(match.group(1))
    if normalized:
      return normalized

  normalized = _canonicalize_language_code(language_value)
  if normalized:
    return normalized

  return None

def _language_label(setting_id):
  language_value = __addon__.getSetting(setting_id)
  if not language_value or language_value == 'Disabled':
    return __language__(33018)
  return language_value

def _as_text(value):
  if value is None:
    return u''
  try:
    if isinstance(value, bytes):
      return value.decode('utf-8', 'replace')
  except Exception:
    pass
  try:
    return str(value)
  except Exception:
    return ''

def _canonicalize_language_code(language_code):
  normalized = _as_text(language_code).strip()
  if not normalized:
    return ''

  normalized = normalized.replace('_', '-').lower()
  normalized = re.sub(r'\s+', '', normalized)
  if not normalized:
    return ''

  match = re.match(r'^([a-z]{2,3})(?:-([a-z0-9]{2,8}))?$', normalized)
  if match is None:
    return ''

  primary = match.group(1)
  if len(primary) == 3:
    primary = ISO3_TO_ISO2_LANGUAGE_CODES.get(primary, primary)

  if not re.match(r'^[a-z]{2,3}$', primary):
    return ''

  return primary

def _language_suffix_aliases(language_code):
  canonical = _canonicalize_language_code(language_code)
  if not canonical:
    return []

  aliases = [canonical]
  for alias in LANGUAGE_CODE_ALIASES.get(canonical, []):
    if alias not in aliases:
      aliases.append(alias)
  return aliases

def _language_tail_matches(tail_lower, language_code, strict):
  for alias in _language_suffix_aliases(language_code):
    if strict:
      pattern = r'^[._-]+%s(?:-[a-z0-9]{2,8})?$' % (re.escape(alias))
      if re.match(pattern, tail_lower):
        return True
    else:
      pattern = r'[._-]+%s(?:-[a-z0-9]{2,8})?$' % (re.escape(alias))
      if re.search(pattern, tail_lower):
        return True
  return False

def _to_utf8_bytes(text):
  if text is None:
    text = ''
  if isinstance(text, bytes):
    return text
  return _as_text(text).encode('utf-8')

def _get_int_setting(setting_id, default_value, minimum_value, maximum_value):
  value = __addon__.getSetting(setting_id)
  try:
    parsed = int(value)
  except Exception:
    parsed = default_value

  if parsed < minimum_value:
    return minimum_value
  if parsed > maximum_value:
    return maximum_value
  return parsed

def _get_bool_setting(setting_id, default_value=False):
  try:
    setting = __addon__.getSetting(setting_id)
  except Exception:
    return default_value
  if setting == '':
    return default_value
  return setting == 'true'

def _is_ai_translation_enabled():
  return __addon__.getSetting('enable_ai_translation') == 'true'

def _is_subtitle_download_enabled():
  return __addon__.getSetting('enable_subtitle_download') == 'true'

def _is_download_auto_on_missing():
  setting = __addon__.getSetting('download_auto_on_missing')
  if setting == '':
    return True
  return setting == 'true'

def _get_download_max_results():
  return _get_int_setting('download_max_results', 12, 3, 50)

def _is_opensubtitles_enabled():
  setting = __addon__.getSetting('provider_opensubtitles_enabled')
  if setting == '':
    return True
  return setting == 'true'

def _is_podnadpisi_enabled():
  setting = __addon__.getSetting('provider_podnadpisi_enabled')
  if setting == '':
    return True
  return setting == 'true'

def _is_subdl_enabled():
  setting = __addon__.getSetting('provider_subdl_enabled')
  if setting == '':
    return False
  return setting == 'true'

def _is_bsplayer_enabled():
  setting = __addon__.getSetting('provider_bsplayer_enabled')
  if setting == '':
    return False
  return setting == 'true'

def _get_opensubtitles_username():
  return __addon__.getSetting('provider_opensubtitles_username').strip()

def _get_opensubtitles_password():
  return __addon__.getSetting('provider_opensubtitles_password').strip()

def _get_opensubtitles_api_key():
  return __addon__.getSetting('provider_opensubtitles_api_key').strip()

def _get_subdl_api_key():
  return __addon__.getSetting('provider_subdl_api_key').strip()

def _build_download_provider_config():
  return {
    'opensubtitles': {
      'enabled': _is_opensubtitles_enabled(),
      'username': _get_opensubtitles_username(),
      'password': _get_opensubtitles_password(),
      'api_key': _get_opensubtitles_api_key(),
      'timeout_seconds': DOWNLOAD_TIMEOUT_SECONDS,
      'max_request_attempts': 2,
      'user_agent': 'SubtitleSuite/%s' % (__version__),
    },
    'podnadpisi': {
      'enabled': _is_podnadpisi_enabled(),
      'timeout_seconds': DOWNLOAD_TIMEOUT_SECONDS,
      'user_agent': 'SubtitleSuite/%s' % (__version__),
    },
    'subdl': {
      'enabled': _is_subdl_enabled(),
      'api_key': _get_subdl_api_key(),
      'timeout_seconds': DOWNLOAD_TIMEOUT_SECONDS,
      'user_agent': 'SubtitleSuite/%s' % (__version__),
    },
    'bsplayer': {
      'enabled': _is_bsplayer_enabled(),
      'timeout_seconds': 20,
      'user_agent': 'BSPlayer/2.x (SubtitleSuite/%s)' % (__version__),
    },
  }

def _is_smart_sync_enabled():
  setting = __addon__.getSetting('enable_smart_sync')
  if setting == '':
    return True
  return setting == 'true'

def _is_smart_sync_frame_rate_correction_enabled():
  return _get_bool_setting('smart_sync_frame_rate_correction', True)

def _is_lucky_download_enabled():
  # Lucky download follows the main download toggle; always enabled by default.
  lucky_explicit = __addon__.getSetting('lucky_enable_download')
  if lucky_explicit in ('true', 'false'):
    return lucky_explicit == 'true'
  return _is_subtitle_download_enabled() if __addon__.getSetting('enable_subtitle_download') != '' else True

def _is_lucky_smartsync_enabled():
  return _get_bool_setting('lucky_enable_smartsync', True)

def _is_lucky_allow_english_likely():
  return _get_bool_setting('lucky_allow_english_likely', True)

def _is_lucky_ai_translate_enabled():
  return _get_bool_setting('lucky_enable_ai_translate', True)

def _is_lucky_prompt_english_test_enabled():
  return _get_bool_setting('lucky_prompt_english_test', True)

def _is_lucky_strict_english_preview_enabled():
  return _get_bool_setting('lucky_strict_english_preview', True)

def _get_smart_sync_mode():
  setting = __addon__.getSetting('smart_sync_mode')
  if _equal_text(setting, 33146):
    return 'auto_prompt'
  return 'manual_only'

def _get_openai_api_key():
  try:
    return __addon__.getSetting('openai_api_key').strip()
  except Exception:
    return ''

def _get_openai_model():
  model = __addon__.getSetting('openai_model')
  if not model:
    model = 'gpt-4.1-mini'
  return model.strip()

def _get_translation_batch_size():
  return OPENAI_TRANSLATION_BATCH_SIZE

def _get_translation_timeout_seconds():
  return OPENAI_REQUEST_TIMEOUT_SECONDS

def _progress_update(progress, percent, line1='', line2=''):
  if progress is None:
    return

  if percent < 0:
    percent = 0
  if percent > 100:
    percent = 100

  try:
    # Kodi 19+ accepts one message. Passing separate lines raises TypeError
    # and previously discarded the counts/retry information on fallback.
    progress.update(percent, '[CR]'.join([line for line in (line1, line2) if line]))
    return
  except Exception:
    pass

  try:
    progress.update(percent)
  except Exception:
    pass

def _wait_for_network_job(job, progress=None, cancel_message='Action cancelled.', poll_cancel=True, on_poll=None):
  """Poll a worker from Kodi's UI thread and discard work after cancellation."""
  monitor_factory = getattr(xbmc, 'Monitor', None)
  monitor = monitor_factory() if monitor_factory is not None else None
  while not job.is_done():
    if monitor is not None and monitor.abortRequested():
      job.cancel()
      raise JobCancelled(cancel_message)
    if on_poll is not None:
      try:
        on_poll()
      except Exception:
        job.cancel()
        raise
    if poll_cancel:
      try:
        if progress is not None and progress.iscanceled():
          job.cancel()
          raise JobCancelled(cancel_message)
      except RuntimeError:
        raise
      except Exception:
        pass
    job.wait(0.05)

  try:
    return job.get_result()
  except JobCancelled:
    raise

def _extract_json_payload(raw_content):
  content = _as_text(raw_content).strip()
  if not content:
    raise RuntimeError('OpenAI returned an empty response.')

  fence_match = FENCED_JSON_REGEX.match(content)
  if fence_match:
    content = fence_match.group(1).strip()

  if not content.startswith('{'):
    start_index = content.find('{')
    end_index = content.rfind('}')
    if start_index >= 0 and end_index > start_index:
      content = content[start_index:end_index + 1]

  payload = json.loads(content)
  if not isinstance(payload, dict):
    raise RuntimeError('OpenAI returned an invalid JSON payload.')
  return payload

def _openai_retryable_status(code):
  return code in (408, 409, 425, 429, 500, 502, 503, 504)


def _openai_retry_delay(attempt_index):
  if attempt_index < len(OPENAI_RETRY_DELAYS_SECONDS):
    return OPENAI_RETRY_DELAYS_SECONDS[attempt_index]
  return OPENAI_RETRY_DELAYS_SECONDS[-1]


def _openai_translate_lines(lines, source_language_code, target_language_code, api_key, model, timeout_seconds, context=None, cancel_event=None, progress_callback=None, status_callback=None):
  global OPENAI_RESPONSE_FORMAT_SUPPORTED
  system_prompt, user_prompt = _build_translation_prompt(
    lines, source_language_code, target_language_code, context=context
  )

  request_payload = {
    'model': model,
    'temperature': 0,
    'messages': [
      {
        'role': 'system',
        'content': system_prompt
      },
      {
        'role': 'user',
        'content': user_prompt
      }
    ]
  }
  if OPENAI_RESPONSE_FORMAT_SUPPORTED is not False:
    request_payload['response_format'] = {
      'type': 'json_schema',
      'json_schema': {
        'name': 'subtitle_translations',
        'strict': True,
        'schema': {
          'type': 'object',
          'properties': {
            'translations': {
              'type': 'array',
              'items': {'type': 'string'},
              'minItems': len(lines),
              'maxItems': len(lines),
            },
          },
          'required': ['translations'],
          'additionalProperties': False,
        },
      },
    }

  raw_response = None
  def check_cancelled():
    if cancel_event is not None and cancel_event.is_set():
      raise JobCancelled()

  def report_status(phase, **details):
    if status_callback is not None:
      status_callback(phase, **details)

  def retry_wait(delay, next_attempt):
    report_status('retry_wait', delay=delay, next_attempt=next_attempt)
    if cancel_event is None:
      time.sleep(delay)
    elif cancel_event.wait(delay):
      raise JobCancelled()

  for request_attempt in range(OPENAI_MAX_REQUEST_ATTEMPTS):
    check_cancelled()
    if progress_callback is not None:
      progress_callback(request_attempt + 1)
    request_data = _to_utf8_bytes(json.dumps(request_payload, ensure_ascii=False))
    request = Request(OPENAI_CHAT_ENDPOINT, data=request_data)
    request.add_header('Content-Type', 'application/json')
    request.add_header('Authorization', 'Bearer %s' % (api_key))
    try:
      response = urlopen(request, timeout=timeout_seconds)
      # Read incrementally so an active response is never cut off by an
      # arbitrary wall-clock limit. The socket timeout still catches stalls.
      response_parts = []
      response_bytes = 0
      try:
        report_status('receiving', response_bytes=0)
        while True:
          check_cancelled()
          if hasattr(response, 'read1'):
            part = response.read1(65536)
          else:
            part = response.read(65536)
          if not part:
            break
          response_bytes += len(part)
          report_status('receiving', response_bytes=response_bytes)
          if response_bytes > OPENAI_MAX_RESPONSE_BYTES:
            raise RuntimeError('OpenAI response exceeded the size limit.')
          response_parts.append(part)
        raw_response = b''.join(response_parts)
      finally:
        try:
          response.close()
        except Exception:
          pass
      if 'response_format' in request_payload:
        OPENAI_RESPONSE_FORMAT_SUPPORTED = True
      break
    except HTTPError as exc:
      body = ''
      try:
        body = _as_text(exc.read())
      except Exception:
        pass
      if getattr(exc, 'code', None) == 400 and 'response_format' in request_payload:
        OPENAI_RESPONSE_FORMAT_SUPPORTED = False
        _log('openai response schema rejected; retrying without response_format', LOG_WARNING)
        del request_payload['response_format']
        continue
      if _openai_retryable_status(getattr(exc, 'code', None)) and request_attempt + 1 < OPENAI_MAX_REQUEST_ATTEMPTS:
        delay = _openai_retry_delay(request_attempt)
        _log(
          'openai request transient HTTP error: code=%s attempt=%d/%d; retrying in %ss'
          % (getattr(exc, 'code', 'unknown'), request_attempt + 1, OPENAI_MAX_REQUEST_ATTEMPTS, delay),
          LOG_WARNING,
        )
        retry_wait(delay, request_attempt + 2)
        continue
      _log('openai request failed: code=%s body=%s' % (getattr(exc, 'code', 'unknown'), body), LOG_ERROR)
      raise TranslationRequestError('OpenAI request failed (%s).' % (getattr(exc, 'code', 'unknown')))
    except (URLError, TimeoutError, OSError) as exc:
      if request_attempt + 1 < OPENAI_MAX_REQUEST_ATTEMPTS:
        delay = _openai_retry_delay(request_attempt)
        _log(
          'openai request transient network error: %s attempt=%d/%d; retrying in %ss'
          % (exc, request_attempt + 1, OPENAI_MAX_REQUEST_ATTEMPTS, delay),
          LOG_WARNING,
        )
        retry_wait(delay, request_attempt + 2)
        continue
      _log('openai request network error after %d attempts: %s' % (OPENAI_MAX_REQUEST_ATTEMPTS, exc), LOG_ERROR)
      raise TranslationRequestError('OpenAI request failed (network error).')
    except JobCancelled:
      raise
    except Exception as exc:
      _log('openai request unexpected error: %s' % (exc), LOG_ERROR)
      raise TranslationRequestError('OpenAI request failed.')

  if raw_response is None:
    raise TranslationRequestError('OpenAI request failed without a response.')
  check_cancelled()

  report_status('checking')
  try:
    response_payload = json.loads(_as_text(raw_response))
  except Exception as exc:
    _log('openai response json parse failed: %s' % (exc), LOG_ERROR)
    raise RuntimeError('OpenAI returned an invalid JSON response.')
  choices = response_payload.get('choices') or []
  if not choices:
    raise RuntimeError('OpenAI returned no choices.')

  message = choices[0].get('message') or {}
  if message.get('refusal'):
    raise RuntimeError('OpenAI refused to translate this block.')
  if choices[0].get('finish_reason') == 'length':
    raise RuntimeError('OpenAI translation response was truncated.')
  message_content = message.get('content')
  try:
    payload = _extract_json_payload(message_content)
  except Exception as exc:
    _log('openai response payload parse failed: %s content=%s' % (exc, _as_text(message_content)[:200]), LOG_ERROR)
    raise RuntimeError('OpenAI returned an invalid translation payload.')
  translations = payload.get('translations')
  if not isinstance(translations, list):
    raise RuntimeError('OpenAI response is missing translations.')

  normalized = []
  for item in translations:
    if not isinstance(item, str):
      raise RuntimeError('OpenAI returned a non-text translation.')
    normalized.append(_as_text(item))

  return normalized

def _copy_subtitle_to_temp(source_path):
  temp_source = os.path.join(__temp__, '%s.srt' % (str(uuid.uuid4())))
  if not xbmcvfs.copy(source_path, temp_source):
    raise RuntimeError(__language__(33043))
  return temp_source

def _get_chardet_module():
  global CHARDET_MODULE
  global CHARDET_LOAD_ATTEMPTED
  if not CHARDET_LOAD_ATTEMPTED:
    CHARDET_LOAD_ATTEMPTED = True
    try:
      import chardet as chardet_module
      CHARDET_MODULE = chardet_module
    except Exception:
      CHARDET_MODULE = None
  return CHARDET_MODULE

def _get_charset_normalizer_from_bytes():
  global CHARSET_NORMALIZER_FROM_BYTES
  global CHARSET_NORMALIZER_LOAD_ATTEMPTED
  if not CHARSET_NORMALIZER_LOAD_ATTEMPTED:
    CHARSET_NORMALIZER_LOAD_ATTEMPTED = True
    try:
      from resources.lib.charset_normalizer.api import from_bytes as charset_normalizer_from_bytes
      CHARSET_NORMALIZER_FROM_BYTES = charset_normalizer_from_bytes
    except Exception:
      CHARSET_NORMALIZER_FROM_BYTES = None
  return CHARSET_NORMALIZER_FROM_BYTES

def _detect_text_encoding(local_subtitle_path):
  try:
    raw_data = _get_action_video_context().read_subtitle_sample(
      local_subtitle_path, ENCODING_SAMPLE_BYTES, binary=True
    )
    if not raw_data:
      raise RuntimeError('subtitle encoding sample is empty')
    encoding = None
    chardet_module = _get_chardet_module()
    if chardet_module is not None:
      detected = chardet_module.detect(raw_data)
      encoding = detected.get('encoding')
    else:
      charset_normalizer_from_bytes = _get_charset_normalizer_from_bytes()
      if charset_normalizer_from_bytes is not None:
        results = charset_normalizer_from_bytes(raw_data)
        best = results.best()
        if best is not None:
          encoding = best.encoding
    if encoding and encoding.lower() == 'gb2312':
      encoding = 'gbk'
    if encoding:
      return encoding
  except Exception as exc:
    _log('encoding detection failed: %s' % (exc), LOG_WARNING)
  return 'utf-8'

def _build_translated_subtitle_path(source_subtitle_path, target_language_code):
  source_directory = os.path.dirname(source_subtitle_path)
  source_filename = os.path.basename(source_subtitle_path)
  source_base = os.path.splitext(source_filename)[0]
  target_code = _canonicalize_language_code(target_language_code)
  if not target_code:
    target_code = target_language_code.lower()

  match = re.match(r'^(.*?)([._-])([a-z]{2,3}(?:-[a-z0-9]{2,8})?)$', source_base, re.IGNORECASE)
  if match:
    translated_base = '%s%s%s' % (match.group(1), match.group(2), target_code)
  else:
    translated_base = '%s-%s' % (source_base, target_code)

  if translated_base.lower() == source_base.lower():
    translated_base = '%s-translated-%s' % (source_base, target_code)

  return os.path.join(source_directory, '%s.srt' % (translated_base))

def _guess_language_code_from_path(path):
  filename = os.path.basename(path)
  base = os.path.splitext(filename)[0]
  suffix_match = LANGUAGE_SUFFIX_REGEX.search(base)
  if suffix_match:
    normalized = _canonicalize_language_code(suffix_match.group(1))
    if normalized:
      return normalized

  for token in reversed(LANGUAGE_TOKEN_REGEX.split(base.lower())):
    normalized = _canonicalize_language_code(token)
    if normalized:
      return normalized
  return 'auto'

def _list_srt_files(folder_path, include_generated=True):
  return _get_action_video_context().list_srt_files(folder_path, include_generated)

def _build_compact_display_name(filename, max_length=72, tail_length=28):
  name = _as_text(filename)
  if len(name) <= max_length:
    return name

  if tail_length < 10:
    tail_length = 10
  head_length = max_length - tail_length - 3
  if head_length < 10:
    head_length = 10
    tail_length = max_length - head_length - 3

  return '%s...%s' % (name[:head_length], name[-tail_length:])

def _detect_language_from_filename(path):
  action_context = _get_action_video_context()
  if path in action_context.filename_language_codes:
    return action_context.filename_language_codes[path]
  filename = os.path.basename(path)
  base = os.path.splitext(filename)[0].lower()

  preferred_codes = [
    _parse_language_code('preferred_language_1'),
    _parse_language_code('preferred_language_2'),
  ]

  candidates = []

  suffix_match = LANGUAGE_SUFFIX_REGEX.search(base)
  if suffix_match:
    candidates.append(suffix_match.group(1))

  for token in reversed(LANGUAGE_TOKEN_REGEX.split(base)):
    if token:
      candidates.append(token)

  seen = {}
  for candidate in candidates:
    normalized = _canonicalize_language_code(candidate)
    if not normalized:
      continue
    if normalized in seen:
      continue
    seen[normalized] = True
    if normalized in preferred_codes:
      action_context.filename_language_codes[path] = normalized
      return normalized
    if normalized in KNOWN_SUBTITLE_LANGUAGE_CODES:
      action_context.filename_language_codes[path] = normalized
      return normalized
  action_context.filename_language_codes[path] = ''
  return ''

def _detect_language_from_content(path):
  max_read = 12288
  raw = _get_action_video_context().read_subtitle_sample(path, ENCODING_SAMPLE_BYTES)
  if raw:
    raw = raw[:max_read]

  text = _as_text(raw).lower()
  if not text:
    return 'unk'

  script_scores = {
    'ru': 0,
    'ar': 0,
    'zh': 0,
    'ja': 0,
    'ko': 0,
  }
  for character in text:
    codepoint = ord(character)
    if 0x0400 <= codepoint <= 0x04FF:
      script_scores['ru'] += 1
    elif 0x0600 <= codepoint <= 0x06FF:
      script_scores['ar'] += 1
    elif 0x4E00 <= codepoint <= 0x9FFF:
      script_scores['zh'] += 1
    elif (0x3040 <= codepoint <= 0x30FF) or (0x31F0 <= codepoint <= 0x31FF):
      script_scores['ja'] += 1
    elif 0xAC00 <= codepoint <= 0xD7AF:
      script_scores['ko'] += 1

  best_script = max(script_scores, key=script_scores.get)
  if script_scores[best_script] >= 6:
    return best_script

  words = re.findall(r"[a-z']+", text)
  if len(words) == 0:
    return 'unk'

  indicators = {
    'en': set(['the', 'and', 'you', 'is', 'are', 'what', 'this', 'that', 'with']),
    'nl': set(['de', 'het', 'een', 'en', 'ik', 'je', 'niet', 'dat', 'van']),
    'fr': set(['le', 'la', 'les', 'et', 'je', 'pas', 'vous', 'est', 'une']),
    'es': set(['el', 'la', 'los', 'las', 'y', 'que', 'de', 'no', 'una']),
    'de': set(['der', 'die', 'das', 'und', 'ich', 'nicht', 'ist', 'ein', 'mit']),
    'it': set(['il', 'la', 'e', 'che', 'non', 'una', 'per', 'con', 'sono']),
    'pt': set(['o', 'a', 'os', 'as', 'e', 'que', 'de', 'não', 'uma']),
  }

  language_scores = {}
  for language_code, marker_words in indicators.items():
    score = 0
    for word in words:
      if word in marker_words:
        score += 1
    language_scores[language_code] = score

  best_language = max(language_scores, key=language_scores.get)
  if language_scores[best_language] >= 3:
    return best_language
  return 'unk'

def _build_subtitle_prepicker_entries(folder_path, filter_season='', filter_episode=''):
  candidate_paths = _list_srt_files(folder_path, include_generated=False)
  filtered_paths = []
  if filter_season and filter_episode:
    for path in candidate_paths:
      if _subtitle_matches_episode(path, filter_season, filter_episode):
        filtered_paths.append(path)
    if len(filtered_paths) > 0:
      _log(
        'subtitle pre-picker episode filter applied: S%sE%s entries=%d/%d dir=%s'
        % (filter_season, filter_episode, len(filtered_paths), len(candidate_paths), folder_path),
        LOG_INFO
      )
      candidate_paths = filtered_paths
    elif len(candidate_paths) > 0:
      _log(
        'subtitle pre-picker episode filter found no matches: S%sE%s dir=%s (showing all=%d)'
        % (filter_season, filter_episode, folder_path, len(candidate_paths)),
        LOG_WARNING
      )

  entries = []
  for path in candidate_paths:
    language_code = _detect_language_from_filename(path)
    source_rank = 1
    if not language_code:
      language_code = _detect_language_from_content(path)
      source_rank = 2
    if not language_code:
      language_code = 'unk'

    label = _subtitle_menu_label(path, compact=True)
    entries.append({
      'label': label,
      'path': path,
      'source_rank': source_rank,
      'unknown_rank': 1 if language_code == 'unk' else 0,
    })

  entries.sort(key=lambda item: (item['unknown_rank'], item['source_rank'], os.path.basename(item['path']).lower()))
  normalized = []
  for item in entries:
    normalized.append((item['label'], item['path']))
  return normalized

def _get_dualsubtitles_work_dir_for_path(path):
  base_dir = os.path.dirname(path)
  work_dir = base_dir if os.path.basename(base_dir).lower() == 'dualsubtitles' else os.path.join(base_dir, 'DualSubtitles')
  try:
    xbmcvfs.mkdirs(work_dir)
  except Exception:
    pass
  _set_writable_permissions_in_dir(work_dir)
  return work_dir

def _set_writable_permissions(path, is_directory=False):
  if not path:
    return
  try:
    mode = int('777', 8) if is_directory else int('666', 8)
    os.chmod(path, mode)
  except Exception:
    pass

def _set_writable_permissions_in_dir(directory_path):
  if not directory_path:
    return
  try:
    _set_writable_permissions(directory_path, is_directory=True)
    _, files = xbmcvfs.listdir(directory_path)
    for file_name in files:
      _set_writable_permissions(os.path.join(directory_path, file_name), is_directory=False)
  except Exception:
    pass

def _dualsubs_work_temp_path(target_path, extension):
  work_dir = _get_dualsubtitles_work_dir_for_path(target_path)
  extension = extension if extension.startswith('.') else ('.%s' % (extension))
  filename = 'smartsync-%s%s' % (str(uuid.uuid4()), extension)
  return os.path.join(work_dir, filename)

def _dualsubs_backup_path(target_path):
  target_name = os.path.basename(target_path)
  work_dir = _get_dualsubtitles_work_dir_for_path(target_path)
  return os.path.join(work_dir, '%s.bak' % (target_name))

def _vfs_file_size(path):
  file_handle = None
  try:
    file_handle = xbmcvfs.File(path)
    return int(file_handle.size())
  finally:
    if file_handle is not None:
      try:
        file_handle.close()
      except Exception:
        pass

def _read_vfs_file(path):
  file_handle = None
  try:
    file_handle = xbmcvfs.File(path)
    return file_handle.read()
  finally:
    if file_handle is not None:
      try:
        file_handle.close()
      except Exception:
        pass

def _validate_staged_srt(path):
  raw_content = _read_vfs_file(path)
  if not raw_content:
    raise RuntimeError('staged subtitle is empty')

  if isinstance(raw_content, bytes):
    text_candidates = []
    for encoding in ('utf-8-sig', 'utf-16', 'cp1252', 'latin-1'):
      try:
        text_candidates.append(raw_content.decode(encoding))
      except Exception:
        pass
  else:
    text_candidates = [_as_text(raw_content)]

  pysubs2 = _load_pysubs2()
  for text in text_candidates:
    try:
      pysubs2.SSAFile.from_string(text, format_='srt')
      return
    except Exception:
      pass
  raise RuntimeError('staged subtitle did not parse as SRT')

def _vfs_atomic_replace(staged_path, target_path):
  try:
    return bool(xbmcvfs.rename(staged_path, target_path))
  except Exception:
    return False

def _stage_and_replace_subtitle(source_path, target_path, suffix):
  return copy_and_replace_atomically(
    source_path,
    target_path,
    xbmcvfs.copy,
    _vfs_atomic_replace,
    _vfs_file_size,
    _validate_staged_srt,
    xbmcvfs.delete,
    lambda destination: same_directory_temp_path(destination, suffix),
  )

def _replace_file_with_dualsubs_backup(source_path, target_path, backup_existing=True):
  had_existing = False
  backup_path = ''
  try:
    had_existing = xbmcvfs.exists(target_path)
  except Exception:
    had_existing = False

  if backup_existing and had_existing:
    backup_path = _dualsubs_backup_path(target_path)
    if xbmcvfs.exists(backup_path):
      xbmcvfs.delete(backup_path)
    if not xbmcvfs.copy(target_path, backup_path):
      raise RuntimeError('backup copy failed')
    _set_writable_permissions(backup_path, is_directory=False)

  _stage_and_replace_subtitle(source_path, target_path, '.replace.srt')

  _set_writable_permissions(target_path, is_directory=False)
  return {
    'target_path': target_path,
    'backup_path': backup_path,
    'had_existing': had_existing,
  }

def _build_smartsync_saved_output_path(target_path):
  directory = os.path.dirname(target_path)
  base = os.path.splitext(os.path.basename(target_path))[0]
  if base.lower().endswith('.smartsync'):
    base = '%s-%s' % (base, str(uuid.uuid4())[:8])
  return os.path.join(directory, '%s.smartsync.srt' % (base))

def _move_file_to_dualsubtitles_folder(path):
  if not path:
    return False

  destination = os.path.join(_get_dualsubtitles_work_dir_for_path(path), os.path.basename(path))
  if path.lower() == destination.lower():
    return True

  if xbmcvfs.exists(destination):
    xbmcvfs.delete(destination)
  if not xbmcvfs.copy(path, destination):
    return False
  _set_writable_permissions(destination, is_directory=False)
  xbmcvfs.delete(path)
  return True

def _cleanup_generated_movie_sidecars(video_dir, video_basename):
  if not video_dir or not video_basename:
    return

  safe_video_basename = _normalize_video_basename(video_basename, fallback=video_basename)

  candidate_names = set([
    ('%s..srt' % (safe_video_basename)).lower(),
    ('%s..ass' % (safe_video_basename)).lower(),
  ])

  file_names = _get_action_video_context().list_directory_files(video_dir)

  for file_name in file_names:
    if file_name.lower() not in candidate_names:
      continue
    source_path = os.path.join(video_dir, file_name)
    if _move_file_to_dualsubtitles_folder(source_path):
      _log('moved generated sidecar to DualSubtitles: %s' % (source_path), LOG_INFO)
    else:
      _log('failed moving generated sidecar to DualSubtitles: %s' % (source_path), LOG_WARNING)

def _derive_output_base_name_from_subtitle(path):
  if not path:
    return 'DualSubtitles'
  base = os.path.splitext(os.path.basename(path))[0]
  if base.lower().endswith('.smartsync'):
    base = base[:-len('.smartsync')]
  match = re.match(r'^(.*?)[._-]([a-z]{2})$', base, re.IGNORECASE)
  if match:
    base = match.group(1)
  if not base:
    return 'DualSubtitles'
  return base

def _build_merged_ass_output_path(primary_subtitle_path):
  base_name = _derive_output_base_name_from_subtitle(primary_subtitle_path)
  work_dir = _get_dualsubtitles_work_dir_for_path(primary_subtitle_path)
  return os.path.join(work_dir, '%s.dual.ass' % (base_name))

def _build_single_ass_output_path(primary_subtitle_path):
  base_name = _derive_output_base_name_from_subtitle(primary_subtitle_path)
  work_dir = _get_dualsubtitles_work_dir_for_path(primary_subtitle_path)
  return os.path.join(work_dir, '%s.single.ass' % (base_name))

def _create_smart_sync_progress():
  progress = None
  try:
    progress = xbmcgui.DialogProgress()
    progress.create(__scriptname__, __language__(33134))
  except Exception:
    progress = None
  return progress

def _close_progress(progress):
  if progress is None:
    return
  try:
    progress.close()
  except Exception:
    pass

def _set_smart_sync_progress(progress, percent, message_id):
  _progress_update(progress, percent, __language__(message_id))

def _is_generated_subtitle_name(path):
  name = os.path.basename(path).lower()
  if name.endswith('.srt.bak'):
    return True
  if name.endswith('.ass.bak'):
    return True
  if '..srt' in name:
    return True
  if '..ass' in name:
    return True
  if '-translated-' in name:
    return True
  if '.translated.' in name:
    return True
  if 'smartsync-' in name:
    return True
  if '.smartsync.' in name:
    return True
  if name.endswith('.dual.srt'):
    return True
  return False

def _select_translation_source_subtitle(video_dir, fallback_dir=''):
  source_dir = video_dir
  candidates = _list_srt_files(source_dir, include_generated=False)
  if len(candidates) == 0 and fallback_dir and fallback_dir != video_dir:
    source_dir = fallback_dir
    candidates = _list_srt_files(source_dir, include_generated=False)

  if len(candidates) == 0:
    _notify(__language__(33077), NOTIFY_WARNING)
    _log('translation source selection failed: no .srt files in video/fallback dir', LOG_WARNING)
    return None

  labels = []
  for path in candidates:
    labels.append(_subtitle_menu_label(path))

  selected = __msg_box__.select(__language__(33078), labels)
  if selected is None or selected < 0:
    _log('translation source selection cancelled', LOG_INFO)
    return None

  source_subtitle = candidates[selected]
  _log('translation source selected: %s' % (source_subtitle), LOG_INFO)
  return source_subtitle

def _unique_paths(paths):
  unique = []
  seen = {}
  for path in paths:
    if not path:
      continue
    key = path.lower()
    if key in seen:
      continue
    seen[key] = True
    unique.append(path)
  return unique

def _safe_basename(path):
  try:
    return os.path.basename(path)
  except Exception:
    return path

def _resolve_episode_filter(video_basename='', preferred_paths=None):
  season, episode = _extract_season_episode(video_basename)
  if season and episode:
    return season, episode

  for path in preferred_paths or []:
    if not path:
      continue
    season, episode = _extract_season_episode(_safe_basename(path))
    if season and episode:
      return season, episode
  return '', ''

def _subtitle_matches_episode(path, season, episode):
  if not path:
    return False
  if not season or not episode:
    return True
  path_season, path_episode = _extract_season_episode(_safe_basename(path))
  return path_season == season and path_episode == episode

def _filter_subtitle_candidates_by_episode(candidates, season, episode):
  if not season or not episode:
    return candidates
  filtered = []
  for label, path in candidates:
    if _subtitle_matches_episode(path, season, episode):
      filtered.append((label, path))
  return filtered

def _subtitle_menu_label(path, compact=False):
  display_name = _safe_basename(path)
  if compact:
    display_name = _build_compact_display_name(display_name)

  language_code = _detect_language_from_filename(path)
  if not language_code:
    language_code = _detect_language_from_content(path)
  if not language_code:
    language_code = 'unk'

  return '[%s] %s' % (language_code.upper(), display_name)

def _load_subtitle_for_processing(subtitle_path):
  pysubs2 = _load_pysubs2()
  local_copy = _copy_subtitle_to_temp(subtitle_path)
  encoding = _detect_text_encoding(local_copy)

  try:
    subtitle_data = pysubs2.load(local_copy, encoding=encoding)
  except Exception:
    subtitle_data = pysubs2.load(local_copy)
  return subtitle_data, local_copy

def _save_subtitle_to_temp(subtitle_data):
  temp_output = os.path.join(__temp__, '%s.srt' % (str(uuid.uuid4())))
  subtitle_data.save(temp_output, encoding='utf-8', format_='srt')
  return temp_output

def _smart_sync_method_label(method_name):
  if method_name == 'ai_anchor':
    return __language__(33100)
  return __language__(33083)

def _collect_smart_sync_reference_candidates(excluded_paths, subtitle1, subtitle2, video_dir, start_dir):
  excluded = {}
  for path in excluded_paths or []:
    if path:
      excluded[path.lower()] = True

  selected_candidates = []
  if subtitle1 and subtitle1.lower() not in excluded:
    selected_candidates.append((__language__(33093) % (_subtitle_menu_label(subtitle1)), subtitle1))
  if subtitle2 and subtitle2.lower() not in excluded:
    selected_candidates.append((__language__(33093) % (_subtitle_menu_label(subtitle2)), subtitle2))

  folder_candidates = []
  for candidate_dir in _unique_paths([video_dir, start_dir]):
    for path in _list_srt_files(candidate_dir, include_generated=False):
      if path.lower() in excluded:
        continue
      folder_candidates.append((__language__(33094) % (_subtitle_menu_label(path)), path))

  merged = []
  for label, path in selected_candidates + folder_candidates:
    merged.append((label, path))

  deduped = []
  seen = {}
  for label, path in merged:
    key = path.lower()
    if key in seen:
      continue
    seen[key] = True
    deduped.append((label, path))

  _, current_video_basename = _current_video_context()
  filter_season, filter_episode = _resolve_episode_filter(current_video_basename, [subtitle1, subtitle2])
  if filter_season and filter_episode:
    filtered = _filter_subtitle_candidates_by_episode(deduped, filter_season, filter_episode)
    if len(filtered) > 0:
      _log(
        'smart sync reference episode filter applied: S%sE%s candidates=%d/%d'
        % (filter_season, filter_episode, len(filtered), len(deduped)),
        LOG_INFO
      )
      return filtered
    _log(
      'smart sync reference episode filter found no matches: S%sE%s (showing all=%d)'
      % (filter_season, filter_episode, len(deduped)),
      LOG_WARNING
    )
  return deduped

def _select_smart_sync_reference(subtitle1, subtitle2, video_dir, start_dir):
  candidates = _collect_smart_sync_reference_candidates([], subtitle1, subtitle2, video_dir, start_dir)
  if len(candidates) == 0:
    _notify(__language__(33095), NOTIFY_WARNING)
    _log('smart sync reference selection failed: no candidates', LOG_WARNING)
    return None

  labels = []
  for label, _ in candidates:
    labels.append(label)
  selected = __msg_box__.select(__language__(33096), labels)
  if selected is None or selected < 0:
    _log('smart sync reference selection cancelled', LOG_INFO)
    return None

  return candidates[selected][1]

def _select_smart_sync_target_for_dual(reference_path, subtitle1, subtitle2):
  candidates = []
  if subtitle1 and subtitle1.lower() != reference_path.lower():
    candidates.append(('subtitle1', subtitle1))
  if subtitle2 and subtitle2.lower() != reference_path.lower():
    candidates.append(('subtitle2', subtitle2))

  if len(candidates) == 0:
    _log('smart sync target selection failed: no target candidates after reference selection', LOG_WARNING)
    return None

  if len(candidates) == 1:
    return candidates[0][1]

  option_labels = []
  for slot, path in candidates:
    if slot == 'subtitle1':
      option_labels.append(__language__(33091) % (_subtitle_menu_label(path)))
    else:
      option_labels.append(__language__(33092) % (_subtitle_menu_label(path)))

  selected = __msg_box__.select(__language__(33090), option_labels)
  if selected is None or selected < 0:
    _log('smart sync target selection cancelled', LOG_INFO)
    return None
  return candidates[selected][1]

def _collect_dual_sync_target_paths(reference_path, subtitle1, subtitle2):
  targets = []
  if subtitle1 and subtitle1.lower() != reference_path.lower():
    targets.append(subtitle1)
  if subtitle2 and subtitle2.lower() != reference_path.lower():
    targets.append(subtitle2)
  return targets

def _openai_find_smart_sync_anchors(reference_samples, target_samples, api_key, model, timeout_seconds):
  user_prompt = (
    'Match subtitle cues that represent the same spoken line.\n'
    'Return JSON only using this exact format:\n'
    '{"pairs":[{"target_id":12,"reference_id":33}]}\n'
    'Rules:\n'
    '- Use only ids from the provided lists.\n'
    '- Return 6 to 24 high-confidence pairs.\n'
    '- Keep pairs ordered by target timeline.\n'
    '- Do not include explanations.\n\n'
    'Reference cues JSON:\n%s\n\n'
    'Target cues JSON:\n%s'
  ) % (
    json.dumps(reference_samples, ensure_ascii=False),
    json.dumps(target_samples, ensure_ascii=False)
  )

  payload = {
    'model': model,
    'temperature': 0,
    'messages': [
      {
        'role': 'system',
        'content': 'You are an expert subtitle aligner. Return only valid JSON.'
      },
      {
        'role': 'user',
        'content': user_prompt
      }
    ]
  }

  request_data = _to_utf8_bytes(json.dumps(payload, ensure_ascii=False))
  request = Request(OPENAI_CHAT_ENDPOINT, data=request_data)
  request.add_header('Content-Type', 'application/json')
  request.add_header('Authorization', 'Bearer %s' % (api_key))

  try:
    response = urlopen(request, timeout=timeout_seconds)
    raw_response = response.read()
  except HTTPError as exc:
    body = ''
    try:
      body = _as_text(exc.read())
    except Exception:
      pass
    _log('smart sync ai request failed: code=%s body=%s' % (getattr(exc, 'code', 'unknown'), body), LOG_ERROR)
    raise RuntimeError('OpenAI request failed (%s).' % (getattr(exc, 'code', 'unknown')))
  except URLError as exc:
    _log('smart sync ai network error: %s' % (exc), LOG_ERROR)
    raise RuntimeError('OpenAI request failed (network error).')
  except Exception as exc:
    _log('smart sync ai request unexpected error: %s' % (exc), LOG_ERROR)
    raise RuntimeError('OpenAI request failed.')

  try:
    response_payload = json.loads(_as_text(raw_response))
  except Exception as exc:
    _log('smart sync ai response parse failed: %s' % (exc), LOG_ERROR)
    raise RuntimeError('OpenAI returned invalid JSON.')

  choices = response_payload.get('choices') or []
  if len(choices) == 0:
    raise RuntimeError('OpenAI returned no choices.')

  message = choices[0].get('message') or {}
  message_content = message.get('content')
  try:
    parsed = _extract_json_payload(message_content)
  except Exception as exc:
    _log('smart sync ai payload parse failed: %s content=%s' % (exc, _as_text(message_content)[:200]), LOG_ERROR)
    raise RuntimeError('OpenAI returned an invalid anchor payload.')

  pairs = parsed.get('pairs')
  if not isinstance(pairs, list):
    raise RuntimeError('OpenAI response is missing pairs.')

  normalized_pairs = []
  for pair in pairs:
    if not isinstance(pair, dict):
      continue
    try:
      normalized_pairs.append({
        'target_id': int(pair.get('target_id')),
        'reference_id': int(pair.get('reference_id')),
      })
    except Exception:
      continue

  if len(normalized_pairs) == 0:
    raise RuntimeError(__language__(33106))
  return normalized_pairs

def _smart_sync_status(message_id, *values):
  fallbacks = {
    33319: 'Comparing playback speeds...',
    33320: 'Finding the overall timing shift...',
    33321: 'Comparing sections of the movie...',
    33322: 'Adjusting subtitle lines...',
    33323: 'Checking the corrected timing...',
    33324: '%d/%d checks completed (%ds elapsed)',
    33325: 'Waiting for AI timing matches (%ds elapsed)',
    33326: 'Loading reference subtitle...',
    33327: 'Loading subtitle to fix...',
    33328: 'Preparing subtitle lines...',
    33329: '%ds elapsed',
  }
  text = __language__(message_id)
  if not text or text == str(message_id):
    text = fallbacks[message_id]
  try:
    return text % values if values else text
  except (TypeError, ValueError):
    return fallbacks[message_id] % values


def _run_smart_sync_job(operation, progress=None, minimum_percent=2, target_label=''):
  state = SmartSyncProgress()
  started_at = time.monotonic()
  last_update = [0.0]
  stages = {
    'load_reference': 33326, 'load_target': 33327, 'prepare': 33328,
    'speed': 33319, 'shift': 33320, 'sections': 33321,
    'adjust': 33322, 'check': 33323, 'ai_adjust': 33322, 'ai_check': 33323,
  }
  def _poll(force=False):
    now = time.monotonic()
    if not force and now - last_update[0] < 0.2:
      return
    last_update[0] = now
    stage, percent, completed, total = state.snapshot()
    elapsed = int(now - started_at)
    if stage == 'ai_wait':
      message = _smart_sync_status(33325, elapsed)
      detail = ''
    else:
      message = _smart_sync_status(stages[stage])
      if stage in ['load_reference', 'load_target', 'prepare']:
        detail = _smart_sync_status(33329, elapsed)
      else:
        detail = _smart_sync_status(33324, int(completed), int(total), elapsed)
    heading = ('SmartSync: %s' % target_label) if target_label else 'SmartSync'
    _progress_update(progress, max(minimum_percent, percent), heading + ' — ' + message, detail)
    _keep_translation_awake()
  _poll(force=True)
  job = CancellableJob(lambda cancel_event: operation(state.report, cancel_event)).start()
  try:
    result = _wait_for_network_job(job, progress, __language__(33072), on_poll=_poll)
    if progress is not None and progress.iscanceled():
      raise JobCancelled(__language__(33072))
    _poll(force=True)
    return result
  except Exception:
    job.cancel()
    raise


def _embedded_reference_windows(reference_path):
  try:
    from resources.lib.embedded_subtitles import get_reference_windows
    return get_reference_windows(reference_path)
  except Exception:
    return []


def _run_smart_sync_local(reference_path, target_path, progress=None, prefer_simple_alignment=False):
  sample_windows = _embedded_reference_windows(reference_path)
  return _run_smart_sync_job(
    lambda report, cancel_event: _run_smart_sync_local_work(
      reference_path, target_path, report, cancel_event, prefer_simple_alignment, sample_windows
    ),
    progress,
    target_label=_language_display_name(_detect_language_from_filename(target_path)) if _detect_language_from_filename(target_path) else '',
  )


def _run_smart_sync_local_work(reference_path, target_path, report, cancel_event, prefer_simple_alignment=False,
                               sample_windows=None):
  reference_subs = None
  target_subs = None
  reference_local = ''
  target_local = ''
  try:
    report('load_reference')
    if cancel_event.is_set():
      raise JobCancelled()
    reference_subs, reference_local = _load_subtitle_for_processing(reference_path)
    report('load_target')
    if cancel_event.is_set():
      raise JobCancelled()
    target_subs, target_local = _load_subtitle_for_processing(target_path)
    report('prepare', 1, 1)
    sync_arguments = {
      'enable_frame_rate_correction': _is_smart_sync_frame_rate_correction_enabled(),
      'progress_callback': report,
      'cancel_event': cancel_event,
      'prefer_simple_alignment': prefer_simple_alignment,
    }
    if sample_windows:
      _log('smart sync using sampled embedded reference: windows=%s target=%s' % (len(sample_windows), target_path), LOG_INFO)
      result = smartsync.sync_local_sampled_reference(
        reference_subs, target_subs, sample_windows, **sync_arguments
      )
    else:
      result = smartsync.sync_local(reference_subs, target_subs, **sync_arguments)
    _log_timing(
      'smartsync_fps_detection',
      time.monotonic() - (float(result.get('fps_detection_ms', 0)) / 1000.0),
      'ratio=%s name=%s margin=%.4f applied=%s detection_ms=%s simple_alignment=%s'
      % (
        result.get('fps_ratio', 1.0),
        result.get('fps_ratio_name', '1.0'),
        float(result.get('fps_margin', 0.0)),
        result.get('fps_applied', False),
        result.get('fps_detection_ms', 0),
        result.get('simple_alignment', False),
      )
    )
    _log('smart sync local result: offset_ms=%s trimmed_opening_cues=%s confidence=%.3f p90=%s' % (
      result.get('estimated_global_offset_ms', 0), result.get('trimmed_opening_cues', 0),
      result.get('confidence', 0.0), result.get('p90_error_ms', 0),
    ), LOG_INFO)
    return result
  finally:
    if reference_local:
      xbmcvfs.delete(reference_local)
    if target_local:
      xbmcvfs.delete(target_local)

def _run_smart_sync_ai(reference_path, target_path):
  api_key = _get_openai_api_key()
  if not api_key:
    _notify(__language__(33104), NOTIFY_WARNING)
    return None

  consent_message = __language__(33101)
  if not __msg_box__.yesno(__scriptname__, consent_message):
    _log('smart sync ai fallback cancelled by user', LOG_INFO)
    return None

  progress = _create_smart_sync_progress()
  try:
    return _run_smart_sync_job(
      lambda report, cancel_event: _run_smart_sync_ai_work(reference_path, target_path, api_key, report, cancel_event),
      progress, minimum_percent=88,
    )
  finally:
    _close_progress(progress)


def _run_smart_sync_ai_work(reference_path, target_path, api_key, report, cancel_event):
  reference_subs = None
  target_subs = None
  reference_local = ''
  target_local = ''
  try:
    report('load_reference')
    if cancel_event.is_set():
      raise JobCancelled()
    reference_subs, reference_local = _load_subtitle_for_processing(reference_path)
    report('load_target')
    if cancel_event.is_set():
      raise JobCancelled()
    target_subs, target_local = _load_subtitle_for_processing(target_path)

    reference_samples = smartsync.build_ai_samples(reference_subs, max_items=70)
    target_samples = smartsync.build_ai_samples(target_subs, max_items=70)
    if len(reference_samples) == 0 or len(target_samples) == 0:
      raise RuntimeError(__language__(33103))

    report('ai_wait')
    if cancel_event.is_set():
      raise JobCancelled()
    anchors = _openai_find_smart_sync_anchors(
      reference_samples,
      target_samples,
      api_key,
      _get_openai_model(),
      _get_translation_timeout_seconds()
    )
    ai_result = smartsync.sync_from_anchor_pairs(reference_subs, target_subs, anchors, progress_callback=report, cancel_event=cancel_event)
    _log('smart sync ai fallback succeeded: anchors=%d confidence=%.3f' % (len(anchors), ai_result.get('confidence', 0.0)), LOG_INFO)
    return ai_result
  finally:
    if reference_local:
      xbmcvfs.delete(reference_local)
    if target_local:
      xbmcvfs.delete(target_local)

def _select_smart_sync_apply_mode():
  options = [
    __language__(33152),
    __language__(33155),
    __language__(33159),
    __language__(33112),
  ]
  selected = __msg_box__.select(__language__(33151), options)
  if selected == 0:
    return 'replace'
  if selected == 1:
    return 'save_as_new'
  if selected == 2:
    return 'playback_only'
  return 'skip'

def _search_better_subtitle_for_target(target_path, video_dir='', video_basename=''):
  if not _is_subtitle_download_enabled():
    _notify(__language__(33172), NOTIFY_WARNING)
    return None

  if not video_dir or not video_basename:
    video_dir, video_basename = _current_video_context()
  if not video_dir or not video_basename:
    _notify(__language__(33116), NOTIFY_WARNING)
    return None

  language_code = _guess_language_code_from_path(target_path)
  if not language_code or language_code == 'auto':
    _notify(__language__(33115), NOTIFY_INFO)
    language_code, language_label = _select_download_language()
    if not language_code:
      return None
  else:
    language_label = _language_display_name(language_code)

  return _run_download_for_language(video_dir, video_basename, language_code, language_label)

def _run_smart_sync_pipeline(reference_path, target_path, allow_ai_fallback=True, video_dir='', video_basename=''):
  smart_sync_started_at = time.monotonic()
  try:
    return _run_smart_sync_pipeline_impl(reference_path, target_path, allow_ai_fallback, video_dir, video_basename)
  finally:
    _log_timing('smartsync_run', smart_sync_started_at)

def _run_smart_sync_pipeline_impl(reference_path, target_path, allow_ai_fallback=True, video_dir='', video_basename=''):
  result = {
    'applied': False,
    'cancelled': False,
    'play_path': target_path,
    'temp_paths': [],
  }
  progress = _create_smart_sync_progress()

  try:
    local_result = _run_smart_sync_local(reference_path, target_path, progress=progress)
  except JobCancelled:
    _close_progress(progress)
    result['cancelled'] = True
    _log('smart sync cancelled during local analysis', LOG_INFO)
    return result
  except Exception as exc:
    _close_progress(progress)
    _log('smart sync local stage failed: %s' % (exc), LOG_WARNING)
    _notify(__language__(33109), NOTIFY_WARNING)
    return result

  _close_progress(progress)
  progress = None
  _notify(__language__(33107) % (_smart_sync_confidence_percent(local_result), local_result.get('median_error_ms', 0)), NOTIFY_INFO)

  chosen_result = local_result
  if local_result.get('low_confidence'):
    low_conf_title = __language__(33099) % (_smart_sync_confidence_percent(local_result), local_result.get('median_error_ms', 0))
    if allow_ai_fallback:
      low_conf_choice = __msg_box__.select(low_conf_title, [__language__(33110), __language__(33111), __language__(33114), __language__(33112)])
      if low_conf_choice == 3 or low_conf_choice < 0:
        _close_progress(progress)
        _log('smart sync skipped due low confidence user choice', LOG_INFO)
        return result

      if low_conf_choice == 2:
        _close_progress(progress)
        better_subtitle = _search_better_subtitle_for_target(target_path, video_dir, video_basename)
        if better_subtitle:
          result['applied'] = True
          result['play_path'] = better_subtitle
        return result

      if low_conf_choice == 1:
        ai_result = None
        try:
          ai_result = _run_smart_sync_ai(reference_path, target_path)
        except JobCancelled:
          result['cancelled'] = True
          _log('smart sync cancelled during AI analysis', LOG_INFO)
          return result
        except Exception as exc:
          _log('smart sync ai stage failed: %s' % (exc), LOG_WARNING)
          ai_result = None

        if ai_result is not None and not ai_result.get('low_confidence'):
          chosen_result = ai_result
          _notify(__language__(33102), NOTIFY_INFO)
        else:
          if ai_result is not None:
            _log(
              'smart sync ai anchors did not pass confidence check: confidence=%.3f p90=%s'
              % (ai_result.get('confidence', 0.0), ai_result.get('p90_error_ms', 0)),
              LOG_WARNING,
            )
          fallback_choice = __msg_box__.select(__language__(33105), [__language__(33110), __language__(33114), __language__(33112)])
          if fallback_choice == 1:
            _close_progress(progress)
            better_subtitle = _search_better_subtitle_for_target(target_path, video_dir, video_basename)
            if better_subtitle:
              result['applied'] = True
              result['play_path'] = better_subtitle
            return result
          if fallback_choice != 0:
            _close_progress(progress)
            return result
    else:
      low_conf_choice = __msg_box__.select(low_conf_title, [__language__(33110), __language__(33114), __language__(33112)])
      if low_conf_choice == 1:
        _close_progress(progress)
        better_subtitle = _search_better_subtitle_for_target(target_path, video_dir, video_basename)
        if better_subtitle:
          result['applied'] = True
          result['play_path'] = better_subtitle
        return result
      if low_conf_choice != 0:
        _close_progress(progress)
        _log('smart sync skipped due low confidence user choice (local-only mode)', LOG_INFO)
        return result

  apply_mode = _select_smart_sync_apply_mode()
  if apply_mode == 'skip':
    _close_progress(progress)
    _log('smart sync skipped at apply mode selection', LOG_INFO)
    return result

  progress = _create_smart_sync_progress()
  _set_smart_sync_progress(progress, 96, 33139)
  try:
    if apply_mode == 'replace':
      sync_apply = _apply_synced_subtitle_to_target(target_path, chosen_result['synced_subs'])
    elif apply_mode == 'save_as_new':
      sync_apply = _save_synced_subtitle_as_new_file(target_path, chosen_result['synced_subs'])
    else:
      sync_apply = _prepare_synced_subtitle_playback_only(target_path, chosen_result['synced_subs'])
    _set_smart_sync_progress(progress, 100, 33140)
  finally:
    _close_progress(progress)
  method_label = _smart_sync_method_label(chosen_result.get('method', 'local'))
  if apply_mode == 'playback_only':
    _notify(__language__(33161), NOTIFY_INFO)
  elif apply_mode == 'save_as_new' and sync_apply['persisted']:
    _notify(__language__(33160) % (os.path.basename(sync_apply.get('play_path', ''))), NOTIFY_INFO)
  elif sync_apply['persisted']:
    _notify(__language__(33108) % (method_label), NOTIFY_INFO)
  else:
    _notify(__language__(33113), NOTIFY_WARNING)

  result['applied'] = True
  result['play_path'] = sync_apply['play_path']
  if sync_apply.get('temp_path'):
    result['temp_paths'].append(sync_apply['temp_path'])
  return result

def _apply_synced_subtitle_to_target(target_path, synced_subs):
  local_synced_temp = _save_subtitle_to_temp(synced_subs)
  synced_temp = local_synced_temp
  work_synced_temp = _dualsubs_work_temp_path(target_path, '.srt')
  if xbmcvfs.copy(local_synced_temp, work_synced_temp):
    synced_temp = work_synced_temp
    _set_writable_permissions(work_synced_temp, is_directory=False)
    xbmcvfs.delete(local_synced_temp)
  try:
    write_result = _replace_file_with_dualsubs_backup(synced_temp, target_path, backup_existing=True)
    xbmcvfs.delete(synced_temp)
    return {
      'play_path': target_path,
      'persisted': True,
      'temp_path': '',
      'backup_path': write_result.get('backup_path', ''),
    }
  except Exception as exc:
    _log('smart sync persist failed for %s (%s)' % (target_path, exc), LOG_WARNING)
    return {
      'play_path': synced_temp,
      'persisted': False,
      'temp_path': synced_temp,
      'backup_path': _dualsubs_backup_path(target_path),
    }

def _save_synced_subtitle_as_new_file(target_path, synced_subs, automatic=False):
  output_path = _build_smartsync_saved_output_path(target_path)
  if automatic:
    output_path = os.path.join(_get_dualsubtitles_work_dir_for_path(target_path), os.path.basename(output_path))
  local_synced_temp = _save_subtitle_to_temp(synced_subs)
  try:
    write_result = _replace_file_with_dualsubs_backup(local_synced_temp, output_path, backup_existing=not automatic)
    xbmcvfs.delete(local_synced_temp)
    return {
      'play_path': output_path,
      'persisted': True,
      'temp_path': '',
      'backup_path': write_result.get('backup_path', ''),
    }
  except Exception as exc:
    _log('smart sync save-as-new failed for %s (%s)' % (output_path, exc), LOG_WARNING)
    return {
      'play_path': local_synced_temp,
      'persisted': False,
      'temp_path': local_synced_temp,
      'backup_path': '',
    }

def _prepare_synced_subtitle_playback_only(target_path, synced_subs):
  local_synced_temp = _save_subtitle_to_temp(synced_subs)
  playback_temp = _dualsubs_work_temp_path(target_path, '.srt')
  if xbmcvfs.copy(local_synced_temp, playback_temp):
    _set_writable_permissions(playback_temp, is_directory=False)
    xbmcvfs.delete(local_synced_temp)
    return {
      'play_path': playback_temp,
      'persisted': False,
      'temp_path': playback_temp,
      'backup_path': '',
    }
  return {
    'play_path': local_synced_temp,
    'persisted': False,
    'temp_path': local_synced_temp,
    'backup_path': '',
  }

def _smart_sync_confidence_percent(sync_result):
  confidence = sync_result.get('confidence', 0.0)
  if confidence < 0:
    confidence = 0
  if confidence > 1:
    confidence = 1
  return int(round(confidence * 100.0))

def _maybe_run_smart_sync(subtitle1, subtitle2, video_dir, start_dir):
  if not _is_smart_sync_enabled():
    _log('smart sync disabled in settings', LOG_DEBUG)
    return subtitle1, subtitle2, []

  if _get_smart_sync_mode() != 'auto_prompt':
    _log('smart sync auto mode disabled (manual only)', LOG_DEBUG)
    return subtitle1, subtitle2, []

  if subtitle1 is None or subtitle2 is None:
    return subtitle1, subtitle2, []

  first_subs = None
  second_subs = None
  first_local = ''
  second_local = ''
  try:
    first_subs, first_local = _load_subtitle_for_processing(subtitle1)
    second_subs, second_local = _load_subtitle_for_processing(subtitle2)
    mismatch = smartsync.assess_pair(first_subs, second_subs)
  except Exception as exc:
    _log('smart sync mismatch detection failed: %s' % (exc), LOG_WARNING)
    return subtitle1, subtitle2, []
  finally:
    if first_local:
      xbmcvfs.delete(first_local)
    if second_local:
      xbmcvfs.delete(second_local)

  if not mismatch.get('likely_mismatch'):
    _log(
      'smart sync mismatch not detected: median=%s offset=%s overlap_improvement=%s'
      % (mismatch.get('raw_median_error_ms'), mismatch.get('estimated_global_offset_ms'), mismatch.get('overlap_improvement')),
      LOG_DEBUG
    )
    return subtitle1, subtitle2, []

  start_message = __language__(33098) % (mismatch.get('raw_median_error_ms', 0), mismatch.get('estimated_global_offset_ms', 0))
  selected_action = __msg_box__.select(start_message, [__language__(33084), __language__(33085)])
  if selected_action != 1:
    _log('smart sync skipped by user after mismatch prompt', LOG_INFO)
    return subtitle1, subtitle2, []

  reference_path = _select_smart_sync_reference(subtitle1, subtitle2, video_dir, start_dir)
  if reference_path is None:
    return subtitle1, subtitle2, []
  available_targets = _collect_dual_sync_target_paths(reference_path, subtitle1, subtitle2)
  if len(available_targets) == 0:
    return subtitle1, subtitle2, []

  target_path = _select_smart_sync_target_for_dual(reference_path, subtitle1, subtitle2)
  if target_path is None:
    return subtitle1, subtitle2, []

  target_paths = [target_path]
  if len(available_targets) > 1:
    also_sync_other = __msg_box__.yesno(__scriptname__, __language__(33141))
    if also_sync_other:
      for other_path in available_targets:
        if other_path.lower() != target_path.lower():
          target_paths.append(other_path)

  updated_subtitle1 = subtitle1
  updated_subtitle2 = subtitle2
  all_temp_paths = []
  applied_count = 0

  for path_to_sync in target_paths:
    sync_apply = _run_smart_sync_pipeline(reference_path, path_to_sync, allow_ai_fallback=False, video_dir=video_dir, video_basename=video_basename)
    if not sync_apply.get('applied'):
      continue

    applied_count += 1
    if path_to_sync.lower() == subtitle1.lower():
      updated_subtitle1 = sync_apply.get('play_path')
    elif path_to_sync.lower() == subtitle2.lower():
      updated_subtitle2 = sync_apply.get('play_path')

    for temp_path in sync_apply.get('temp_paths', []):
      all_temp_paths.append(temp_path)

  if applied_count == 0:
    return subtitle1, subtitle2, []

  if applied_count > 1:
    _notify(__language__(33142), NOTIFY_INFO)

  return updated_subtitle1, updated_subtitle2, all_temp_paths

def _run_manual_smart_sync_action():
  if not _is_smart_sync_enabled():
    _notify(__language__(33131), NOTIFY_WARNING)
    return

  video_dir, video_basename = _current_video_context()
  _cleanup_generated_movie_sidecars(video_dir, video_basename)
  start_dir = _resolve_start_dir(video_dir)
  base_dir = video_dir or start_dir

  reference_path, reference_dir = _browse_for_subtitle(__language__(33124), base_dir)
  if reference_path is None:
    return
  if not reference_path.lower().endswith('.srt') or reference_path.startswith(__temp__):
    _notify(__language__(33123), NOTIFY_WARNING)
    return

  target_path, _ = _browse_for_subtitle(__language__(33122), reference_dir)
  if target_path is None:
    return
  if not target_path.lower().endswith('.srt') or target_path.startswith(__temp__):
    _notify(__language__(33123), NOTIFY_WARNING)
    return
  if reference_path.lower() == target_path.lower():
    _notify(__language__(33097), NOTIFY_WARNING)
    return

  sync_apply = _run_smart_sync_pipeline(reference_path, target_path, video_dir=video_dir, video_basename=video_basename)
  if sync_apply.get('cancelled'):
    return
  if not sync_apply.get('applied'):
    _show_manual_smartsync_completion(False, synced_count=0)
    return

  synced_primary_path = sync_apply.get('play_path') or target_path
  synced_temp_paths = []
  for temp_path in sync_apply.get('temp_paths', []):
    synced_temp_paths.append(temp_path)

  def _finalize_manual_sync_playback(path_one, path_two=None, temp_paths=None):
    return _finalize_selected_subtitle_paths(
      path_one,
      path_two,
      subtitle1_dir=os.path.dirname(path_one),
      smart_sync_temp_files=temp_paths or [],
      show_notifications=False,
      register_download_item=False,
      preserve_timing=True
    )

  synced_count = 1
  if not __msg_box__.yesno(__scriptname__, __language__(33143)):
    finalized = _finalize_manual_sync_playback(synced_primary_path, None, synced_temp_paths)
    _show_manual_smartsync_completion(bool(finalized), synced_count=(synced_count if finalized else 0))
    return

  second_target_path, _ = _browse_for_subtitle(__language__(33144), reference_dir)
  if second_target_path is None:
    finalized = _finalize_manual_sync_playback(synced_primary_path, None, synced_temp_paths)
    _show_manual_smartsync_completion(bool(finalized), synced_count=(synced_count if finalized else 0))
    return
  if not second_target_path.lower().endswith('.srt') or second_target_path.startswith(__temp__):
    _notify(__language__(33123), NOTIFY_WARNING)
    finalized = _finalize_manual_sync_playback(synced_primary_path, None, synced_temp_paths)
    _show_manual_smartsync_completion(bool(finalized), synced_count=(synced_count if finalized else 0))
    return
  if second_target_path.lower() == reference_path.lower() or second_target_path.lower() == target_path.lower():
    _notify(__language__(33097), NOTIFY_WARNING)
    finalized = _finalize_manual_sync_playback(synced_primary_path, None, synced_temp_paths)
    _show_manual_smartsync_completion(bool(finalized), synced_count=(synced_count if finalized else 0))
    return

  second_sync_apply = _run_smart_sync_pipeline(reference_path, second_target_path, video_dir=video_dir, video_basename=video_basename)
  if not second_sync_apply.get('applied'):
    finalized = _finalize_manual_sync_playback(synced_primary_path, None, synced_temp_paths)
    if finalized:
      _show_manual_smartsync_completion(False, synced_count=synced_count, partial_failure=True)
    else:
      _show_manual_smartsync_completion(False, synced_count=0)
    return

  synced_secondary_path = second_sync_apply.get('play_path') or second_target_path
  for temp_path in second_sync_apply.get('temp_paths', []):
    synced_temp_paths.append(temp_path)
  synced_count += 1
  finalized = _finalize_manual_sync_playback(synced_primary_path, synced_secondary_path, synced_temp_paths)
  _show_manual_smartsync_completion(bool(finalized), synced_count=(synced_count if finalized else 0))

def _load_pysubs2():
  try:
    import pysubs2
  except Exception:
    from resources.lib import pysubs2
  return pysubs2

def _create_translation_checkpoint(temp_source, source_path, source_code, target_code, model):
  return TranslationCheckpoint(
    os.path.join(__profile__, 'translation_progress'),
    temp_source, source_path, source_code, target_code, model,
  )

def _keep_translation_awake():
  # Reset only while processing subtitles; no persistent settings or global inhibit
  # flag to leave behind if Kodi terminates the script.
  try:
    xbmc.executebuiltin('ResetScreensaver')
  except Exception:
    pass

def _translation_status(message_id, *values):
  # Kodi may cache the old language file after a live add-on update. Missing
  # or outdated labels must never abort a running network worker.
  fallbacks = {
    33316: '%d/%d lines translated; waiting for AI (%ds)',
    33317: '%d/%d lines translated; connection retry %d/%d (%ds)',
    33318: '%s[CR]Try translating again to continue from saved progress.',
    33330: '%s to %s | Block %d/%d',
    33331: '%d/%d lines translated | %s elapsed',
    33332: 'Waiting for AI (%ds)',
    33333: 'Connection retry %d/%d; waiting for AI (%ds)',
    33334: 'Connection retry %d/%d in %ds',
    33335: 'Receiving AI reply (%d KB)',
    33336: 'Checking translated lines...',
    33337: 'Translation needs another try (%d/%d)',
    33338: 'Saving translated progress...',
    33339: 'Saving translated subtitle...',
    33340: 'Continuing from %d saved lines',
    33341: 'Translation complete',
    33342: '%s to %s',
    33343: 'Translation retry %d/%d; waiting for AI (%ds)',
  }
  try:
    label = __language__(message_id)
    if not label or label == str(message_id):
      label = fallbacks[message_id]
    return label % values
  except (TypeError, ValueError):
    return fallbacks[message_id] % values

def _translate_subtitle_file(source_subtitle_path, source_language_code, target_language_code):
  api_key = _get_openai_api_key()
  if not api_key:
    raise RuntimeError(__language__(33067))

  model = _get_openai_model()
  batch_size = _get_translation_batch_size()
  timeout_seconds = _get_translation_timeout_seconds()

  temp_source = ''
  temp_output = ''
  progress = None
  checkpoint = None
  try:
    pysubs2 = _load_pysubs2()
    temp_source = _copy_subtitle_to_temp(source_subtitle_path)
    encoding = _detect_text_encoding(temp_source)

    try:
      subtitle_data = pysubs2.load(temp_source, encoding=encoding)
    except Exception:
      subtitle_data = pysubs2.load(temp_source)

    subtitle_lines = []
    for line in subtitle_data:
      if _as_text(line.text).strip():
        subtitle_lines.append(line)

    if len(subtitle_lines) == 0:
      raise RuntimeError('No subtitle lines available for translation.')

    source_texts = [_as_text(line.text) for line in subtitle_lines]
    completed_translations = []
    try:
      checkpoint = _create_translation_checkpoint(
        temp_source, source_subtitle_path, source_language_code, target_language_code, model,
      )
      cached = checkpoint.load()
      if cached and len(cached) <= len(source_texts):
        completed_translations = validate_translation_block(
          source_texts[:len(cached)], cached, source_language_code, target_language_code,
        )
    except Exception as exc:
      _log('ai translation checkpoint unavailable: %s' % exc, LOG_WARNING)

    _keep_translation_awake()
    progress = xbmcgui.DialogProgress()
    progress.create(__scriptname__, __language__(33064))

    translated_count = len(completed_translations)
    for index, translated_text in enumerate(completed_translations):
      subtitle_lines[index].text = translated_text
    total_lines = len(subtitle_lines)
    total_characters = max(1, sum(len(text) for text in source_texts))
    translated_characters = sum(len(text) for text in source_texts[:translated_count])
    pending_chunks = _split_translation_lines(
      subtitle_lines[translated_count:], batch_size, OPENAI_TRANSLATION_MAX_SOURCE_CHARACTERS
    )
    block_index = 0
    completed_blocks = 0
    total_blocks = len(pending_chunks)
    translation_started_at = time.monotonic()
    source_label = _language_display_name(source_language_code)
    target_label = _language_display_name(target_language_code)

    def _show_translation_status(message, active_block=None, complete=False):
      elapsed = max(0, int(time.monotonic() - translation_started_at))
      duration = '%d:%02d' % (elapsed // 60, elapsed % 60)
      block = completed_blocks if active_block is None else active_block
      summary = _translation_status(33330, source_label, target_label, block, total_blocks)
      if not total_blocks:
        summary = _translation_status(33342, source_label, target_label)
      counts = _translation_status(33331, translated_count, total_lines, duration)
      percent = 100 if complete else int((99.0 * translated_characters) / total_characters)
      _progress_update(progress, percent, summary, '%s[CR]%s' % (counts, message))

    metadata = _current_video_metadata()
    _, video_basename = _current_video_context()
    season, episode = _extract_season_episode(video_basename)
    translation_context = {
      'title': metadata.get('title', '') or video_basename,
      'year': metadata.get('year', '') or _extract_release_year(video_basename),
      'kind': 'TV show' if metadata.get('tvshow_title', '') or season or episode else 'movie',
      'show_title': metadata.get('tvshow_title', ''),
      'season': season,
      'episode': episode,
      'genre': metadata.get('genre', ''),
      'plot': metadata.get('plot', ''),
      'cast': metadata.get('cast', []),
      'previous_source_lines': source_texts[max(0, translated_count - 3):translated_count],
      'previous_translated_lines': completed_translations[-2:],
    }
    if translated_count:
      _log('ai translation resumed: translated_lines=%d/%d' % (translated_count, total_lines), LOG_INFO)
    _show_translation_status(
      _translation_status(33340, translated_count) if translated_count else __language__(33328),
      1 if pending_chunks else None,
    )
    while pending_chunks:
      try:
        if progress.iscanceled():
          raise JobCancelled(__language__(33072))
      except RuntimeError:
        raise
      except Exception:
        pass

      chunk_lines = pending_chunks.pop(0)
      request_lines = []
      for item in chunk_lines:
        request_lines.append(_as_text(item.text))

      block_index += 1
      block_started_at = time.monotonic()
      block_attempts = [1]
      translation_attempt = [0]
      def _request_translation_block():
        translation_attempt[0] += 1
        request_status = TranslationRequestProgress()
        last_update = [0.0]

        def _poll_translation():
          now = time.monotonic()
          if now - last_update[0] < 1.0:
            return
          last_update[0] = now
          _keep_translation_awake()
          state = request_status.snapshot()
          if state['phase'] == 'retry_wait':
            message = _translation_status(33334, state['next_attempt'], OPENAI_MAX_REQUEST_ATTEMPTS, state['remaining'])
          elif state['phase'] == 'receiving':
            message = _translation_status(33335, (state.get('response_bytes', 0) + 1023) // 1024)
          elif state['phase'] == 'checking':
            message = _translation_status(33336)
          elif state['attempt'] > 1:
            message = _translation_status(33333, state['attempt'], OPENAI_MAX_REQUEST_ATTEMPTS, state['elapsed'])
          elif translation_attempt[0] > 1:
            message = _translation_status(33343, translation_attempt[0], 2, state['elapsed'])
          else:
            message = _translation_status(33332, state['elapsed'])
          _show_translation_status(message, completed_blocks + 1)

        def _translate_worker(cancel_event):
          if cancel_event.is_set():
            raise JobCancelled()
          return _openai_translate_lines(
            request_lines,
            source_language_code,
            target_language_code,
            api_key,
            model,
            timeout_seconds,
            context=translation_context,
            cancel_event=cancel_event,
            progress_callback=request_status.attempt_started,
            status_callback=request_status.report,
          )

        waiting_message = _translation_status(33343, translation_attempt[0], 2, 0) if translation_attempt[0] > 1 else _translation_status(33332, 0)
        _show_translation_status(waiting_message, completed_blocks + 1)
        job = CancellableJob(_translate_worker).start()
        result = _wait_for_network_job(job, progress, __language__(33072), on_poll=_poll_translation)
        _show_translation_status(_translation_status(33336), completed_blocks + 1)
        return result

      def _record_translation_block_failure(attempt, exc):
        block_attempts[0] = attempt
        if attempt < 2:
          _show_translation_status(_translation_status(33337, attempt + 1, 2), completed_blocks + 1)
        if isinstance(exc, TranslationValidationError) and getattr(exc, 'source_echo_check_fired', False):
          _log('ai translation source-echo check fired: block=%d attempt=%d' % (block_index, attempt), LOG_WARNING)
        _log(
          'ai translation block %d attempt %d/%d failed: %s'
          % (block_index, attempt, 2, exc),
          LOG_WARNING
        )

      try:
        translated_lines = translate_block_with_one_retry(
          request_lines,
          _request_translation_block,
          _record_translation_block_failure,
          source_language_code=source_language_code,
          target_language_code=target_language_code,
        )
      except JobCancelled:
        raise
      except TranslationRequestError as exc:
        # Shrinking a block cannot repair an exhausted connection failure or
        # invalid API key. Avoid recursively multiplying the network retries.
        _log('ai translation paused at block %d: %s' % (block_index, exc), LOG_WARNING)
        raise TranslationRequestError(_translation_status(33318, _as_text(exc)))
      except Exception as exc:
        source_echo = isinstance(exc, TranslationValidationError) and getattr(exc, 'source_echo_check_fired', False)
        if len(chunk_lines) > 1 and not source_echo:
          midpoint = len(chunk_lines) // 2
          pending_chunks[0:0] = [chunk_lines[:midpoint], chunk_lines[midpoint:]]
          total_blocks += 1
          _log(
            'ai translation block %d failed after %d attempts; splitting %d lines into %d and %d: %s'
            % (block_index, block_attempts[0], len(chunk_lines), midpoint, len(chunk_lines) - midpoint, exc),
            LOG_WARNING,
          )
          continue
        _log(
          'ai translation block %d failed after %d attempts; stopping without writing output: %s error=%s'
          % (block_index, block_attempts[0], _as_text(request_lines[0]) if request_lines else '', exc),
          LOG_ERROR,
        )
        raise RuntimeError(
          'AI translation failed at block %d after %d attempts.' % (block_index, block_attempts[0])
        )
      finally:
        _log_timing(
          'translation_block',
          block_started_at,
          'block=%d attempts=%d' % (block_index, block_attempts[0]),
        )

      try:
        if progress.iscanceled():
          raise JobCancelled(__language__(33072))
      except RuntimeError:
        raise
      except Exception:
        pass

      for item_index in range(len(chunk_lines)):
        chunk_lines[item_index].text = translated_lines[item_index]

      completed_translations.extend(translated_lines)
      translated_count += len(chunk_lines)
      translated_characters += sum(len(line) for line in request_lines)
      completed_blocks += 1
      _show_translation_status(_translation_status(33338))
      if checkpoint is not None:
        try:
          checkpoint.save(completed_translations)
        except Exception as exc:
          _log('ai translation checkpoint save failed: %s' % exc, LOG_WARNING)
      translation_context['previous_source_lines'] = request_lines[-3:]
      translation_context['previous_translated_lines'] = translated_lines[-2:]

    _log(
      'ai translation summary: blocks=%d translated_lines=%d/%d'
      % (block_index, translated_count, total_lines),
      LOG_INFO,
    )

    try:
      if progress.iscanceled():
        raise JobCancelled(__language__(33072))
    except RuntimeError:
      raise
    except Exception:
      pass

    temp_output = os.path.join(__temp__, '%s.srt' % (str(uuid.uuid4())))
    _show_translation_status(_translation_status(33339))
    subtitle_data.save(temp_output, encoding='utf-8', format_='srt')

    translated_path = _build_translated_subtitle_path(source_subtitle_path, target_language_code)
    try:
      _replace_file_with_dualsubs_backup(temp_output, translated_path, backup_existing=True)
    except Exception as write_exc:
      _log('ai translation write failed for %s (%s)' % (translated_path, write_exc), LOG_WARNING)
      raise RuntimeError(__language__(33071))

    _log('ai translation wrote subtitle=%s model=%s' % (translated_path, model), LOG_INFO)
    _show_translation_status(_translation_status(33341), complete=True)
    if checkpoint is not None:
      try:
        checkpoint.clear()
      except Exception as exc:
        _log('ai translation checkpoint cleanup failed: %s' % exc, LOG_WARNING)
    return translated_path
  finally:
    if progress is not None:
      _keep_translation_awake()
      try:
        progress.close()
      except Exception:
        pass
    if temp_source:
      xbmcvfs.delete(temp_source)
    if temp_output:
      xbmcvfs.delete(temp_output)

def _build_translation_targets_for_automatch(automatch):
  targets = []
  language1 = _parse_language_code('preferred_language_1')
  language2 = _parse_language_code('preferred_language_2')
  if not language1 or not language2 or language1 == language2:
    return targets

  if automatch['mode'] == 'partial':
    if automatch['missing'] == 'subtitle2':
      targets.append({
        'slot': 'subtitle2',
        'code': language2,
        'label': _language_label('preferred_language_2')
      })
    elif automatch['missing'] == 'subtitle1':
      targets.append({
        'slot': 'subtitle1',
        'code': language1,
        'label': _language_label('preferred_language_1')
      })
  elif automatch['mode'] == 'none':
    targets.append({
      'slot': 'subtitle1',
      'code': language1,
      'label': _language_label('preferred_language_1')
    })
    targets.append({
      'slot': 'subtitle2',
      'code': language2,
      'label': _language_label('preferred_language_2')
    })

  return targets

def _prompt_ai_translation_plan(automatch, video_dir, start_dir):
  result = {
    'status': 'skip',
    'source': None,
    'targets': [],
  }

  if not _is_ai_translation_enabled():
    return result

  if automatch['mode'] not in ['partial', 'none']:
    return result

  targets = _build_translation_targets_for_automatch(automatch)
  if len(targets) == 0:
    return result

  if not _get_openai_api_key():
    _notify(__language__(33067), NOTIFY_WARNING)
    _log('ai translation prompt skipped: openai_api_key is empty', LOG_WARNING)
    return result

  if len(targets) == 1:
    translate_option = __language__(33075) % (targets[0]['label'])
  else:
    translate_option = __language__(33076) % (targets[0]['label'], targets[1]['label'])

  options = [
    __language__(33074),
    translate_option
  ]
  selected = __msg_box__.select(__language__(33079), options)
  if selected != 1:
    _log('ai translation skipped by user selection', LOG_INFO)
    return result

  source_dir = video_dir
  if not _is_usable_browse_dir(source_dir):
    source_dir = start_dir
  source_subtitle = _select_translation_source_subtitle(source_dir, start_dir)
  if source_subtitle is None:
    return result

  result['status'] = 'translate'
  result['source'] = source_subtitle
  result['targets'] = targets
  return result

def _run_ai_translation_plan(plan, automatch):
  result = {
    'status': 'skip',
    'subtitle1': automatch.get('subtitle1'),
    'subtitle2': automatch.get('subtitle2'),
  }

  if plan.get('status') != 'translate':
    return result

  source_subtitle = plan.get('source')
  targets = plan.get('targets') or []
  if not source_subtitle or len(targets) == 0:
    return result

  source_language_code = _guess_language_code_from_path(source_subtitle)
  try:
    for target in targets:
      translated_path = _translate_subtitle_file(source_subtitle, source_language_code, target['code'])
      if target['slot'] == 'subtitle1':
        result['subtitle1'] = translated_path
      else:
        result['subtitle2'] = translated_path
      _notify(__language__(33065) % (target['label'], os.path.basename(translated_path)), NOTIFY_INFO)
      _log('ai translation target complete: slot=%s path=%s' % (target['slot'], translated_path), LOG_INFO)

    result['status'] = 'success'
    if len(targets) > 1:
      _notify(__language__(33080) % (targets[0]['label'], targets[1]['label']), NOTIFY_INFO)
    return result
  except Exception as exc:
    result['status'] = 'failed'
    result['subtitle1'] = automatch.get('subtitle1')
    result['subtitle2'] = automatch.get('subtitle2')
    _notify(__language__(33066), NOTIFY_WARNING)
    _log('ai translation plan failed: %s' % (exc), LOG_ERROR)
    return result

def _preferred_translation_targets():
  targets = []
  language1 = _parse_language_code('preferred_language_1')
  language2 = _parse_language_code('preferred_language_2')

  if language1:
    targets.append({
      'code': language1,
      'label': _language_label('preferred_language_1')
    })
  if language2 and language2 != language1:
    targets.append({
      'code': language2,
      'label': _language_label('preferred_language_2')
    })
  return targets

def _run_manual_translation_action():
  if not _is_ai_translation_enabled():
    _notify(__language__(33130), NOTIFY_WARNING)
    return

  if not _get_openai_api_key():
    _notify(__language__(33067), NOTIFY_WARNING)
    return

  targets = _preferred_translation_targets()
  if len(targets) == 0:
    _notify(__language__(33125), NOTIFY_WARNING)
    return

  video_dir, _ = _current_video_context()
  start_dir = _resolve_start_dir(video_dir)
  source_subtitle = _select_translation_source_subtitle(video_dir, start_dir)
  if source_subtitle is None:
    return

  options = []
  if len(targets) == 1:
    options.append(__language__(33127) % (targets[0]['label']))
  else:
    options.append(__language__(33127) % (targets[0]['label']))
    options.append(__language__(33127) % (targets[1]['label']))
    options.append(__language__(33128) % (targets[0]['label'], targets[1]['label']))

  selected = __msg_box__.select(__language__(33126), options)
  if selected is None or selected < 0:
    _log('manual translation target selection cancelled', LOG_INFO)
    return

  selected_targets = []
  if len(targets) == 1:
    selected_targets = [targets[0]]
  else:
    if selected == 0:
      selected_targets = [targets[0]]
    elif selected == 1:
      selected_targets = [targets[1]]
    else:
      selected_targets = [targets[0], targets[1]]

  source_language_code = _guess_language_code_from_path(source_subtitle)
  created = []
  for target in selected_targets:
    try:
      translated_path = _translate_subtitle_file(source_subtitle, source_language_code, target['code'])
      created.append((target, translated_path))
      _notify(__language__(33065) % (target['label'], os.path.basename(translated_path)), NOTIFY_INFO)
      _log('manual translation created: target=%s path=%s' % (target['code'], translated_path), LOG_INFO)
    except JobCancelled:
      _notify(__language__(33072), NOTIFY_INFO)
      _log('manual translation cancelled; completed blocks kept for resume', LOG_INFO)
      break
    except TranslationRequestError as exc:
      _notify(_as_text(exc).replace('[CR]', ' '), NOTIFY_WARNING, timeout=8000)
      _log('manual translation paused for %s: %s' % (target['code'], exc), LOG_WARNING)
      break
    except Exception as exc:
      _notify(__language__(33066), NOTIFY_WARNING)
      _log('manual translation failed for %s: %s' % (target['code'], exc), LOG_WARNING)

  if len(created) == 0:
    return

  if len(created) > 1:
    _notify(__language__(33080) % (created[0][0]['label'], created[1][0]['label']), NOTIFY_INFO)

  for _, translated_path in created:
    Download(translated_path)

def _notify_manual_translation_hint():
  if not _is_ai_translation_enabled():
    return
  if not _get_openai_api_key():
    return
  _notify(__language__(33153), NOTIFY_INFO, timeout=5000)

def _run_restore_backup_action():
  video_dir, _ = _current_video_context()
  start_dir = _resolve_start_dir(video_dir)
  base_dir = video_dir or start_dir

  target_path, _ = _browse_for_subtitle(__language__(33154), base_dir)
  if target_path is None:
    return
  if not target_path.lower().endswith('.srt') or target_path.startswith(__temp__):
    _notify(__language__(33123), NOTIFY_WARNING)
    return

  backup_path = _dualsubs_backup_path(target_path)
  if not xbmcvfs.exists(backup_path):
    _notify(__language__(33156), NOTIFY_WARNING)
    _log('restore backup failed: no backup found for %s' % (target_path), LOG_WARNING)
    return

  try:
    _stage_and_replace_subtitle(backup_path, target_path, '.restore.srt')
    _set_writable_permissions(target_path, is_directory=False)
    _notify(__language__(33157) % (os.path.basename(target_path)), NOTIFY_INFO)
    _log('restored backup: target=%s backup=%s' % (target_path, backup_path), LOG_INFO)
  except Exception as exc:
    _notify(__language__(33158), NOTIFY_WARNING)
    _log('restore backup failed for %s (%s)' % (target_path, exc), LOG_WARNING)

def _build_download_query(video_basename):
  return clean_filename_title(_normalize_video_basename(video_basename))

def _build_download_context(video_dir, video_basename):
  safe_video_basename = _normalize_video_basename(video_basename, fallback=_as_text(video_basename).strip())
  query = _build_download_query(safe_video_basename)
  season, episode = _extract_season_episode(safe_video_basename)
  metadata = _current_video_metadata()
  season = metadata.get('season') or season
  episode = metadata.get('episode') or episode
  is_tvshow = bool(metadata.get('tvshow_title') or (season and episode))
  title = metadata.get('tvshow_title') if is_tvshow else (
    metadata.get('original_title') or metadata.get('title'))
  if title and _normalize_video_basename(title).lower() == safe_video_basename.lower():
    title = _build_download_query(title)
  query = title or query
  year = _as_text(metadata.get('year', ''))
  if not re.match(r'^(19|20)\d{2}$', year):
    year = _extract_release_year(safe_video_basename)
  video_path = _current_video_file_path()
  file_hash, file_size = _compute_file_hash_and_size(video_path)
  return {
    'video_dir': video_dir,
    'video_basename': safe_video_basename,
    'video_path': video_path,
    'query': query,
    # An episode's air year is often different from the series' start year.
    'year': '' if is_tvshow else year,
    'season': season,
    'episode': episode,
    'is_tvshow': is_tvshow,
    'imdb_id': metadata.get('imdb_id', ''),
    'parent_imdb_id': metadata.get('parent_imdb_id', ''),
    'title': metadata.get('title', ''),
    'original_title': metadata.get('original_title', ''),
    'tvshow_title': metadata.get('tvshow_title', ''),
    'file_hash': file_hash,
    'video_hash': file_hash,
    'file_size': file_size,
  }

def _tokenize_release(text):
  tokens = re.findall(r'[^\W_]+', _as_text(text).casefold())
  filtered = []
  for token in tokens:
    if len(token) <= 1:
      continue
    if token in RELEASE_NOISE_TOKENS:
      continue
    filtered.append(token)
  return filtered

def _release_similarity_score(video_basename, release_name):
  video_tokens = set(_tokenize_release(video_basename))
  release_tokens = set(_tokenize_release(release_name))
  if len(video_tokens) == 0 or len(release_tokens) == 0:
    return 0
  overlap = len(video_tokens.intersection(release_tokens))
  return int(round((100.0 * overlap) / float(len(video_tokens))))

def _unknown_match_likelihood_score(video_basename, release_name, similarity_score=0):
  video_signature = _build_release_signature(video_basename)
  release_signature = _build_release_signature(release_name)

  video_title_tokens = set(video_signature.get('title_tokens', []))
  release_title_tokens = set(release_signature.get('title_tokens', []))
  overlap_count = len(video_title_tokens.intersection(release_title_tokens))
  if len(video_title_tokens) == 0:
    overlap_ratio = 0.0
  else:
    overlap_ratio = float(overlap_count) / float(len(video_title_tokens))

  title_ratio = 0.0
  if len(video_title_tokens) > 0 and len(release_title_tokens) > 0:
    title_ratio = difflib.SequenceMatcher(
      None,
      ' '.join(sorted(video_title_tokens)),
      ' '.join(sorted(release_title_tokens))
    ).ratio()

  score = int(round((55.0 * overlap_ratio) + (20.0 * title_ratio) + (0.20 * float(similarity_score or 0))))

  video_year = _as_text(video_signature.get('year', '')).strip()
  release_year = _as_text(release_signature.get('year', '')).strip()
  if video_year and release_year:
    if video_year == release_year:
      score += 10
    else:
      score -= 12

  video_source = _as_text(video_signature.get('source', '')).strip()
  release_source = _as_text(release_signature.get('source', '')).strip()
  if video_source and release_source:
    if video_source == release_source:
      score += 6
    else:
      score -= 4

  video_resolution = _as_text(video_signature.get('resolution', '')).strip()
  release_resolution = _as_text(release_signature.get('resolution', '')).strip()
  if video_resolution and release_resolution:
    if video_resolution == release_resolution:
      score += 5
    else:
      score -= 2

  video_codec = _as_text(video_signature.get('codec', '')).strip()
  release_codec = _as_text(release_signature.get('codec', '')).strip()
  if video_codec and release_codec and video_codec == release_codec:
    score += 3

  if len(video_title_tokens) >= 3 and overlap_count < 2:
    score -= 22
  elif len(video_title_tokens) >= 2 and overlap_count < 1:
    score -= 18
  elif overlap_count == 0:
    score -= 12

  if score < 0:
    score = 0
  if score > 100:
    score = 100

  return {
    'score': score,
    'title_overlap': overlap_count,
    'title_overlap_ratio': overlap_ratio,
  }

def _extract_season_episode(text):
  raw = _as_text(text)
  if not raw:
    return '', ''
  try:
    raw = unquote(raw)
  except Exception:
    pass

  match = re.search(r'[sS](\d{1,3})[.\-_\s]?[eE](\d{1,3})', raw)
  if match:
    return match.group(1).zfill(2), match.group(2).zfill(2)

  match = re.search(r'\b(\d{1,2})[xX](\d{1,3})\b', raw)
  if match:
    try:
      # Guard against codec-like artifacts such as "20x265" from URL-encoded stream names.
      if int(match.group(2)) >= 200:
        return '', ''
    except Exception:
      pass
    return match.group(1).zfill(2), match.group(2).zfill(2)

  return '', ''

def _extract_release_year(text):
  tokens = re.findall(r'\b(19\d{2}|20\d{2})\b', _as_text(text))
  if len(tokens) == 0:
    return ''
  return tokens[-1]

def _normalize_release_token(token):
  value = _as_text(token).lower().strip()
  if not value:
    return ''
  if value in ['blu', 'ray', 'blu-ray']:
    return 'bluray'
  if value == 'web-dl':
    return 'webdl'
  if value in ['ddp5', 'dd5']:
    return 'ddp'
  if value in ['dovi', 'dolbyvision']:
    return 'dv'
  return value

def _detect_group_value(token_set, groups):
  for group_name in groups:
    if len(groups[group_name].intersection(token_set)) > 0:
      return group_name
  return ''

def _detect_source_group(token_set):
  normalized = set([_normalize_release_token(token) for token in token_set if token])
  if 'web' in normalized and 'dl' in normalized:
    normalized.add('webdl')
  if 'blu' in normalized and 'ray' in normalized:
    normalized.add('bluray')
  return _detect_group_value(normalized, RELEASE_SOURCE_GROUPS)

def _detect_resolution(token_set):
  for token in token_set:
    match = re.match(r'^(2160|1080|720|576|540|480|360|240)p?$', token)
    if match:
      return '%sp' % (match.group(1))
  return ''

def _detect_codec(token_set):
  normalized = set([_normalize_release_token(token) for token in token_set if token])
  return _detect_group_value(normalized, RELEASE_CODEC_GROUPS)

def _detect_hdr_profile(token_set):
  normalized = set([_normalize_release_token(token) for token in token_set if token])
  return _detect_group_value(normalized, RELEASE_HDR_GROUPS)

def _release_title_tokens(token_set):
  title_tokens = []
  for token in token_set:
    if not token or len(token) <= 1:
      continue
    if token in RELEASE_NOISE_TOKENS:
      continue
    if token in RELEASE_AUDIO_TOKENS:
      continue
    if token in ['web', 'webdl', 'webrip', 'bluray', 'bdrip', 'brrip', 'dvd', 'hdtv', 'hevc', 'hdr', 'dv']:
      continue
    if re.match(r'^(19\d{2}|20\d{2})$', token):
      continue
    if re.match(r'^(2160|1080|720|576|540|480|360|240)p?$', token):
      continue
    if re.match(r'^s\d{1,3}e\d{1,3}$', token):
      continue
    title_tokens.append(token)
  return sorted(title_tokens)

@lru_cache(maxsize=512)
def _build_release_signature(text):
  # Release names recur across providers and retries. Callers only read these values.
  raw_tokens = re.findall(r'[a-z0-9]+', _as_text(text).lower())
  token_set = set([_normalize_release_token(token) for token in raw_tokens if token])
  season, episode = _extract_season_episode(text)
  signature = {
    'tokens': token_set,
    # Episode titles and encoder tags are not part of the series/movie identity.
    'title_tokens': sorted(set(re.findall(r'[^\W_]+', clean_filename_title(text).casefold()))),
    'source': _detect_source_group(token_set),
    'resolution': _detect_resolution(token_set),
    'codec': _detect_codec(token_set),
    'hdr': _detect_hdr_profile(token_set),
    'audio': token_set.intersection(RELEASE_AUDIO_TOKENS),
    'year': _extract_release_year(text),
    'season': season,
    'episode': episode,
    'group': _release_group(text),
    'edition': _release_edition(text),
  }
  return signature

def _release_group(text):
  value = re.sub(r'\.(?:mkv|mp4|avi|srt|ass|ssa)$', '', _as_text(text), flags=re.I)
  value = re.sub(r'\.(?:en|eng|nl|dut|ru|rus)$', '', value, flags=re.I)
  match = re.search(r'\S-([a-z0-9]+)(?:\[[^\]]*\])?$', value, re.I)
  if not match:
    return ''
  group = match.group(1).lower()
  tokens = {group}
  if (_detect_resolution(tokens) or _detect_source_group(tokens) or _detect_codec(tokens) or
      _detect_hdr_profile(tokens) or group in RELEASE_AUDIO_TOKENS or group in ('dl', 'rip')):
    return ''
  return group

def _release_edition(text):
  value = _as_text(text).lower()
  boundary = re.search(r'\bs\d{1,3}[ ._-]?e\d{1,3}\b|\b\d{1,2}x\d{1,3}\b|\b(?:19|20)\d{2}\b', value)
  if not boundary:
    return ()
  value = value[boundary.end():]
  editions = []
  for edition, pattern in (
      ('extended', r'\bextended\b'), ('uncut', r'\buncut\b'), ('unrated', r'\bunrated\b'),
      ('directors-cut', r'\bdirector[\W_]*s?[\W_]*cut\b'), ('theatrical', r'\btheatrical\b')):
    if re.search(pattern, value):
      editions.append(edition)
  return tuple(editions)

def _evaluate_download_sync_likelihood(video_basename, release_name, result):
  # Heuristic scoring inspired by a4kSubtitles matching ideas, re-implemented for this addon.
  provider_tier = _as_text(result.get('provider_sync_tier', '')).lower()
  if result.get('hash_match'):
    provider_tier = 'exact'
  if provider_tier not in ['exact', 'likely']:
    provider_tier = ''

  similarity_score = _release_similarity_score(video_basename, release_name)
  video_signature = _build_release_signature(video_basename)
  release_signature = _build_release_signature(release_name)
  video_title_tokens = set(video_signature.get('title_tokens', []))
  release_title_tokens = set(release_signature.get('title_tokens', []))
  title_overlap_count = len(video_title_tokens.intersection(release_title_tokens))
  title_similarity = _release_similarity_score(clean_filename_title(video_basename), clean_filename_title(release_name))
  score = int(round(0.35 * title_similarity))
  hard_conflict = False
  identity_conflict = False
  title_strict_ok = True

  if video_signature['season'] and release_signature['season']:
    if video_signature['season'] == release_signature['season']:
      score += 8
    else:
      score -= 22
      hard_conflict = True
      identity_conflict = True
  if video_signature['episode'] and release_signature['episode']:
    if video_signature['episode'] == release_signature['episode']:
      score += 22
    else:
      score -= 35
      hard_conflict = True
      identity_conflict = True

  if video_signature['year'] and release_signature['year']:
    if video_signature['year'] == release_signature['year']:
      score += 10
    else:
      score -= 14
      hard_conflict = True
      identity_conflict = True

  if video_signature['source'] and release_signature['source']:
    if video_signature['source'] == release_signature['source']:
      score += 18
    else:
      score -= 20
      hard_conflict = True

  if video_signature['resolution'] and release_signature['resolution']:
    if video_signature['resolution'] == release_signature['resolution']:
      score += 2

  if video_signature['codec'] and release_signature['codec']:
    if video_signature['codec'] == release_signature['codec']:
      score += 1

  if video_signature['hdr'] and release_signature['hdr']:
    if video_signature['hdr'] == release_signature['hdr']:
      score += 1

  audio_overlap = len(video_signature['audio'].intersection(release_signature['audio']))
  if audio_overlap > 0:
    score += 1

  group_match = bool(video_signature['group'] and video_signature['group'] == release_signature['group'])
  if group_match:
    score += 12
  elif video_signature['group'] and release_signature['group']:
    score -= 4
  edition_conflict = video_signature['edition'] != release_signature['edition']
  if edition_conflict:
    score -= 30
    hard_conflict = True
  if provider_tier == 'exact':
    score += 10

  if len(video_signature['title_tokens']) > 0 and len(release_signature['title_tokens']) > 0:
    title_ratio = difflib.SequenceMatcher(
      None,
      ' '.join(video_signature['title_tokens']),
      ' '.join(release_signature['title_tokens'])
    ).ratio()
    score += int(round(title_ratio * 12.0))
    if title_ratio < 0.15 and similarity_score < 35:
      hard_conflict = True
  else:
    title_ratio = 0.0

  if len(video_title_tokens) >= 3:
    if title_overlap_count < 2:
      score -= 28
      hard_conflict = True
      title_strict_ok = False
  elif len(video_title_tokens) == 2:
    if title_overlap_count < 1:
      score -= 24
      hard_conflict = True
      title_strict_ok = False
  elif len(video_title_tokens) == 1:
    if title_overlap_count == 0:
      score -= 20
      hard_conflict = True
      title_strict_ok = False

  if score < 0:
    score = 0
  if score > 100:
    score = 100

  if result.get('hash_match'):
    tier = 'exact'
    score = max(score, 95)
    # A verified file match is stronger evidence than release-name guesses.
    hard_conflict = False
    identity_conflict = False
    title_strict_ok = True
  elif score >= 60 and not hard_conflict and title_strict_ok:
    tier = 'likely'
  else:
    tier = 'unknown'

  if provider_tier == 'likely' and tier == 'unknown' and score >= 45 and not hard_conflict and title_strict_ok:
    tier = 'likely'

  if result.get('hash_match'):
    reason = 'File match; timing not verified yet.'
  elif identity_conflict:
    reason = 'Different episode or year.'
  elif edition_conflict:
    reason = 'Different or unspecified cut.'
  elif video_signature['source'] and release_signature['source'] and video_signature['source'] != release_signature['source']:
    reason = 'Different source; timing may differ.'
  elif not title_strict_ok:
    reason = 'Title does not match reliably.'
  elif group_match:
    reason = 'Same release group; timing unverified.'
  elif tier == 'likely':
    reason = 'Release details match; timing unverified.'
  else:
    reason = 'Too few release details to predict sync.'

  return {
    'tier': tier,
    'score': score,
    'hard_conflict': hard_conflict,
    'identity_conflict': identity_conflict,
    'release_group_match': group_match,
    'reason': reason,
    'title_overlap': title_overlap_count,
    'title_strict_ok': title_strict_ok,
    'similarity_score': similarity_score,
  }

def _sync_tier_badge(sync_tier):
  if sync_tier == 'exact':
    return '[SYNC]'
  if sync_tier == 'likely':
    return '[LIKELY]'
  return '[?]'

def _download_candidate_sort_key(item):
  sync_tier = _as_text(item.get('sync_tier', 'unknown')).lower()
  tier_rank = int(item.get('sync_tier_rank', SYNC_TIER_PRIORITY.get(sync_tier, 0)))
  sync_score = int(item.get('sync_score', 0))
  unknown_likelihood = int(item.get('unknown_match_likelihood', 0))

  if sync_tier == 'unknown':
    tier_score = unknown_likelihood
  else:
    tier_score = 200 + sync_score

  return (
    -int(bool(item.get('hash_match'))),
    -tier_rank,
    -tier_score,
    -sync_score,
    -int(bool(item.get('release_group_match'))),
    int(bool(item.get('ai_translated') or item.get('machine_translated'))),
    -int(bool(item.get('from_trusted'))),
    -int(item.get('rank_score', 0)),
    -int(item.get('similarity_score', 0)),
    -int(item.get('provider_score', 0)),
    _as_text(item.get('release_name', '')).lower()
  )

def _rank_download_results(video_basename, language_code, results):
  ranked = []
  target_language = _canonicalize_language_code(language_code)
  for result in results:
    language = _canonicalize_language_code(result.get('language', ''))
    language_score = 100 if language == target_language else 0
    if target_language and language and language != target_language:
      continue
    provider_score = int(result.get('provider_score') or 0)
    sync_eval = _evaluate_download_sync_likelihood(video_basename, result.get('release_name', ''), result)
    if sync_eval.get('identity_conflict'):
      continue
    similarity_score = sync_eval['similarity_score']
    unknown_eval = _unknown_match_likelihood_score(video_basename, result.get('release_name', ''), similarity_score=similarity_score)
    hearing_penalty = 8 if result.get('hearing_impaired') else 0
    rank_score = int((0.30 * similarity_score) + (0.25 * language_score) + (0.15 * provider_score) + (0.30 * sync_eval.get('score', 0))) - hearing_penalty
    result['rank_score'] = rank_score
    result['similarity_score'] = similarity_score
    result['sync_score'] = int(sync_eval.get('score', 0))
    result['sync_tier'] = sync_eval.get('tier', 'unknown')
    result['sync_tier_rank'] = SYNC_TIER_PRIORITY.get(result['sync_tier'], 0)
    result['hard_conflict'] = bool(sync_eval.get('hard_conflict'))
    result['identity_conflict'] = bool(sync_eval.get('identity_conflict'))
    result['release_group_match'] = bool(sync_eval.get('release_group_match'))
    result['sync_reason'] = sync_eval.get('reason', '')
    result['unknown_match_likelihood'] = int(unknown_eval.get('score', 0))
    result['unknown_title_overlap'] = int(unknown_eval.get('title_overlap', 0))
    ranked.append(result)

  ranked.sort(key=_download_candidate_sort_key)
  return ranked

def _download_result_menu_label(result):
  language_code = _canonicalize_language_code(result.get('language', '')) or 'unk'
  sync_tier = _as_text(result.get('sync_tier', 'unknown')).lower()
  provider_label = _provider_colored_label(result)
  rating_label = _provider_stars(result)
  return '%s %s [B]%s[/B]  %s' % (
    _sync_tier_icon_markup(sync_tier),
    _language_flag_label(language_code),
    _language_display_name(language_code),
    '%s %s' % (provider_label, rating_label)
  )

def _sync_tier_short(sync_tier):
  if sync_tier == 'exact':
    return 'SYNC'
  if sync_tier == 'likely':
    return 'LIKELY'
  return '?'

def _release_traits_label(release_name):
  signature = _build_release_signature(release_name)
  traits = []

  source = _as_text(signature.get('source', '')).strip()
  if source:
    traits.append(source.upper())

  resolution = _as_text(signature.get('resolution', '')).strip()
  if resolution:
    traits.append(resolution)

  codec = _as_text(signature.get('codec', '')).strip()
  if codec:
    traits.append(codec.upper())

  hdr = _as_text(signature.get('hdr', '')).strip()
  if hdr:
    traits.append(hdr.upper())

  audio = sorted(list(signature.get('audio', [])))
  if len(audio) > 0:
    traits.append('/'.join([token.upper() for token in audio[:2]]))

  return ' '.join(traits)

def _download_result_detail_label(result):
  release_name = _as_text(result.get('release_name', '')).strip()
  if not release_name:
    release_name = 'subtitle'
  sync_tier = _as_text(result.get('sync_tier', 'unknown')).lower()
  sync_hint = _sync_tier_hint(sync_tier)
  hi_label = ' [HI]' if result.get('hearing_impaired') else ''
  return '[COLOR gray]%s %s[/COLOR]%s' % (sync_hint, _build_compact_display_name(release_name, 76, 30), hi_label)

def _language_flag_label(language_code):
  code = _canonicalize_language_code(language_code)
  if not code:
    return u'\u25A1'
  flag = LANGUAGE_FLAG_EMOJI.get(code, '')
  if flag:
    return flag
  return '[%s]' % (code.upper())

def _sync_tier_icon_markup(sync_tier):
  if sync_tier == 'exact':
    return '[COLOR springgreen]✓[/COLOR]'
  if sync_tier == 'likely':
    return '[COLOR gold]≈[/COLOR]'
  return '[COLOR gray]%s[/COLOR]' % (__language__(33305))

def _sync_tier_hint(sync_tier):
  if sync_tier == 'exact':
    return u'\u2713'
  if sync_tier == 'likely':
    return u'\u2248'
  return __language__(33305)

def _provider_stars(result):
  try:
    provider_score = int(result.get('provider_score', 0))
  except Exception:
    provider_score = 0

  filled = int(round(float(provider_score) / 20.0))
  if filled < 0:
    filled = 0
  if filled > 5:
    filled = 5
  empty = 5 - filled
  if empty < 0:
    empty = 0
  return '[COLOR gold]%s[/COLOR][COLOR gray]%s[/COLOR]' % ((u'\u2605' * filled), (u'\u2606' * empty))

def _download_flag_icon_path(language_code):
  code = _canonicalize_language_code(language_code) or ''
  alias_map = {
    'en': 'gb',
  }
  if code in alias_map:
    code = alias_map.get(code, code)
  path = ''
  if code:
    path = os.path.join(__flags__, '%s.png' % (code.lower()))
    if xbmcvfs.exists(path):
      return path
  fallback = os.path.join(__flags__, 'default.png')
  if xbmcvfs.exists(fallback):
    return fallback
  if path:
    return path
  return fallback

def _download_sync_icon_path(sync_tier):
  tier = _as_text(sync_tier).lower()
  if tier == 'exact':
    file_name = 'exact.png'
  elif tier == 'likely':
    file_name = 'likely.png'
  else:
    file_name = 'unknown.png'

  path = os.path.join(__syncicons__, file_name)
  if xbmcvfs.exists(path):
    return path

  fallback = os.path.join(__syncicons__, 'unknown.png')
  if xbmcvfs.exists(fallback):
    return fallback
  return path

def _sync_tier_window_label(sync_tier):
  tier = _as_text(sync_tier).lower()
  if tier == 'exact':
    return '[COLOR springgreen]%s[/COLOR]' % (_sync_tier_text(sync_tier))
  if tier == 'likely':
    return '[COLOR gold]%s[/COLOR]' % (_sync_tier_text(sync_tier))
  return '[COLOR gray]%s[/COLOR]' % (_sync_tier_text(sync_tier))

def _sync_tier_inline_label(sync_tier):
  tier = _as_text(sync_tier).lower()
  if tier == 'exact':
    return '[COLOR springgreen]%s[/COLOR]' % (_sync_tier_text(sync_tier))
  if tier == 'likely':
    return '[COLOR gold]%s[/COLOR]' % (_sync_tier_text(sync_tier))
  return '[COLOR gray]%s[/COLOR]' % (_sync_tier_text(sync_tier))

def _sync_tier_text(sync_tier):
  tier = _as_text(sync_tier).lower()
  if tier == 'exact':
    return 'File match'
  if tier == 'likely':
    return 'Likely match'
  return 'Timing unknown'

def _compact_release_traits_label(release_name):
  traits = _release_traits_label(release_name)
  if not traits:
    return ''
  compact = traits.replace(' ', ' · ').lower()
  if len(compact) > 74:
    return '%s...' % (compact[:71])
  return compact

def _build_download_window_listitem(result):
  release_name = _as_text(result.get('release_name', '')).strip()
  if not release_name:
    release_name = 'subtitle'
  release_display = _build_compact_display_name(release_name, 76, 30)

  language_code = _canonicalize_language_code(result.get('language', '')) or 'unk'
  language_name = _language_display_name(language_code)
  provider_line = _provider_colored_label(result)
  stars_line = _provider_stars(result)
  sync_tier = _as_text(result.get('sync_tier', 'unknown')).lower()
  sync_line = _sync_tier_window_label(sync_tier)
  hi_line = ' [COLOR gold]HI[/COLOR]' if result.get('hearing_impaired') else ''
  extra_line_override = _as_text(result.get('display_extra_line', '')).strip()
  extra_line = extra_line_override or result.get('sync_reason') or _compact_release_traits_label(release_name)
  flag_icon = _download_flag_icon_path(language_code)
  sync_icon = _download_sync_icon_path(sync_tier)

  try:
    item = xbmcgui.ListItem(label=release_display, label2=language_name)
  except Exception:
    item = xbmcgui.ListItem(release_display)

  item.setProperty('release_line', release_display)
  item.setProperty('provider_line', '%s%s' % (provider_line, hi_line))
  item.setProperty('stars_line', stars_line)
  item.setProperty('sync_line', sync_line)
  item.setProperty('language_line', language_code.upper())
  item.setProperty('extra_line', extra_line)
  item.setProperty('flag_icon', flag_icon)
  item.setProperty('sync_icon', sync_icon)

  try:
    item.setArt({
      'icon': flag_icon,
      'thumb': sync_icon,
    })
  except Exception:
    pass

  try:
    item.setProperty('sync', 'true' if sync_tier in ['exact', 'likely'] else 'false')
    item.setProperty('hearing_imp', 'true' if result.get('hearing_impaired') else 'false')
  except Exception:
    pass
  return item

def _select_download_result_dialog_select(results, language_label, reason=''):
  option_labels = []
  option_items = []
  for item in results:
    option_labels.append(_download_result_browser_label2(item))
    option_items.append(_build_download_browser_listitem(item))

  heading = reason or (__language__(33178) % language_label)
  try:
    return __msg_box__.select(heading, option_items, useDetails=True)
  except TypeError:
    try:
      return __msg_box__.select(heading, option_items)
    except Exception:
      return __msg_box__.select(heading, option_labels)
  except Exception:
    return __msg_box__.select(heading, option_labels)

def _select_download_result_with_custom_window(results, language_label, video_basename, reason=''):
  if DownloadPickerDialog is None:
    return _select_download_result_dialog_select(results, language_label, reason=reason)

  provider_names = _configured_download_provider_names()
  providers_label = ' | '.join(provider_names)
  dialog_items = []
  for item in results:
    dialog_items.append(_build_download_window_listitem(item))

  try:
    dialog = DownloadPickerDialog(
      DOWNLOAD_PICKER_XML,
      __cwd__,
      'default',
      '1080i',
      heading=('I Feel Lucky - %s subtitles' % language_label) if reason else (__language__(33178) % language_label),
      explanation=reason,
      subtitle=video_basename,
      providers=providers_label,
      listitems=dialog_items
    )
    dialog.doModal()
    selected = int(dialog.selected_index)
    del dialog
    if selected >= 0 and selected < len(results):
      return selected
    return -1
  except Exception as exc:
    _log('custom download picker failed, falling back to default selector (%s)' % (exc), LOG_WARNING)
    return _select_download_result_dialog_select(results, language_label, reason=reason)

def _build_download_result_listitem(result):
  language_code = _canonicalize_language_code(result.get('language', '')) or 'unk'
  label = _download_result_menu_label(result)
  label2 = _download_result_detail_label(result)
  try:
    item = xbmcgui.ListItem(label=label, label2=label2)
  except Exception:
    item = xbmcgui.ListItem(label)
    try:
      item.setLabel2(label2)
    except Exception:
      pass

  try:
    provider_score = int(result.get('provider_score', 0))
  except Exception:
    provider_score = 0
  provider_rating = int(round(float(provider_score) / 20.0))
  if provider_rating < 0:
    provider_rating = 0
  if provider_rating > 5:
    provider_rating = 5

  try:
    item.setArt({
      'icon': str(provider_rating),
      'thumb': language_code.lower(),
    })
  except Exception:
    pass

  try:
    sync_tier = _as_text(result.get('sync_tier', '')).lower()
    item.setProperty('sync', 'true' if sync_tier in ['exact', 'likely'] else 'false')
    item.setProperty('hearing_imp', 'true' if result.get('hearing_impaired') else 'false')
  except Exception:
    pass
  return item

def _provider_color(provider_value):
  provider_key = _as_text(provider_value).strip().lower()
  if provider_key in DOWNLOAD_PROVIDER_COLORS:
    return DOWNLOAD_PROVIDER_COLORS[provider_key]
  if provider_key in ['opensubtitles', 'open subtitles']:
    return DOWNLOAD_PROVIDER_COLORS.get('opensubtitles', 'white')
  if provider_key in ['podnadpisi', 'podnapisi']:
    return DOWNLOAD_PROVIDER_COLORS.get('podnadpisi', 'white')
  if provider_key == 'subdl':
    return DOWNLOAD_PROVIDER_COLORS.get('subdl', 'white')
  if provider_key in ['bsplayer', 'bs player']:
    return DOWNLOAD_PROVIDER_COLORS.get('bsplayer', 'white')
  return 'white'

def _provider_colored_label(result):
  provider_name = _as_text(result.get('provider', 'provider')).strip() or 'provider'
  color = _provider_color(result.get('provider_key', provider_name))
  return '[COLOR %s]%s[/COLOR]' % (color, provider_name)

def _language_display_name(language_code):
  code = _canonicalize_language_code(language_code) or _as_text(language_code).lower().strip()
  if not code:
    return __language__(33018)
  try:
    name = xbmc.convertLanguage(code, xbmc.ENGLISH_NAME)
    if name and name.strip() and name.lower().strip() != code:
      return name
  except Exception:
    pass
  return code.upper()

def _download_result_browser_label2(result):
  release_name = _as_text(result.get('release_name', '')).strip()
  if not release_name:
    release_name = 'subtitle'
  item_name, item_ext = os.path.splitext(release_name)
  if item_name:
    release_display = item_name.replace('.', ' ').replace('_', ' ')
  else:
    release_display = release_name.replace('.', ' ').replace('_', ' ')
  if item_ext:
    ext_label = item_ext.replace('.', '').upper()
  else:
    ext_label = 'SRT'

  sync_tier = _as_text(result.get('sync_tier', 'unknown')).lower()
  provider_label = _provider_colored_label(result)
  hi_label = ''
  if result.get('hearing_impaired'):
    hi_label = ' [COLOR gold]HI[/COLOR]'
  sync_label = _sync_tier_inline_label(sync_tier)
  base_line = '%s ([B]%s[/B]) ([B]%s%s[/B]) [COLOR gray]|[/COLOR] %s' % (release_display, ext_label, provider_label, hi_label, sync_label)
  extra_line = _as_text(result.get('display_extra_line', '')).strip()
  if extra_line:
    return '%s[CR][COLOR gray]%s[/COLOR]' % (base_line, extra_line)
  # Layout intentionally mirrors a4k's native subtitle list style:
  # "<release> (EXT) (Provider)" with provider color emphasis.
  return base_line

def _a4k_thumb_language_code(language_code):
  code = _canonicalize_language_code(language_code) or _as_text(language_code).lower().strip()
  if not code:
    return 'en'
  if code == 'en':
    return 'gb'
  if len(code) > 2:
    return code[:2]
  return code

def _build_download_browser_listitem(result):
  language_code = _canonicalize_language_code(result.get('language', '')) or 'unk'
  label = _language_display_name(language_code)
  label2 = _download_result_browser_label2(result)

  try:
    item = xbmcgui.ListItem(label=label, label2=label2, offscreen=True)
  except Exception:
    item = xbmcgui.ListItem(label)
    try:
      item.setLabel2(label2)
    except Exception:
      pass

  provider_score = int(result.get('provider_score', 0))
  provider_rating = int(round(float(provider_score) / 20.0))
  if provider_rating < 0:
    provider_rating = 0
  if provider_rating > 5:
    provider_rating = 5

  try:
    item.setArt({
      'icon': str(provider_rating),
      'thumb': _a4k_thumb_language_code(language_code),
    })
  except Exception:
    pass

  sync_tier = _as_text(result.get('sync_tier', '')).lower()
  sync_value = 'true' if sync_tier == 'exact' else 'false'
  try:
    item.setProperty('sync', sync_value)
    item.setProperty('hearing_imp', 'true' if result.get('hearing_impaired') else 'false')
  except Exception:
    pass
  return item

def _select_download_language():
  options = []
  languages = []

  preferred1 = _parse_language_code('preferred_language_1')
  preferred2 = _parse_language_code('preferred_language_2')

  if preferred1:
    options.append('%s (%s)' % (_language_label('preferred_language_1'), preferred1.upper()))
    languages.append(preferred1)
  if preferred2 and preferred2 != preferred1:
    options.append('%s (%s)' % (_language_label('preferred_language_2'), preferred2.upper()))
    languages.append(preferred2)

  options.append(__language__(33197))
  last_language = _canonicalize_language_code(_as_text(__addon__.getSetting('last_download_language')))
  preselect = -1
  if last_language in languages:
    preselect = languages.index(last_language)
  try:
    selected = __msg_box__.select(__language__(33185), options, preselect=preselect)
  except TypeError:
    selected = __msg_box__.select(__language__(33185), options)
  if selected is None or selected < 0:
    return None, ''

  if selected < len(languages):
    code = languages[selected]
    try:
      __addon__.setSetting('last_download_language', code)
    except Exception:
      pass
    return code, code.upper()

  custom_code = ''
  try:
    custom_code = __msg_box__.input(__language__(33196))
  except Exception:
    custom_code = ''
  normalized = _canonicalize_language_code(custom_code)
  if not normalized:
    _notify(__language__(33194), NOTIFY_WARNING)
    return None, ''
  try:
    __addon__.setSetting('last_download_language', normalized)
  except Exception:
    pass
  return normalized, normalized.upper()

def _notify_download_provider_warning_once(provider_name, message):
  key = _as_text(provider_name).lower()
  if not key:
    return
  if DOWNLOAD_PROVIDER_WARNING_SHOWN.get(key):
    return
  DOWNLOAD_PROVIDER_WARNING_SHOWN[key] = True
  _notify(message, NOTIFY_WARNING, timeout=5000)

def _format_download_provider_user_message(provider, exc, auth_error=False):
  provider_name = _as_text(getattr(provider, 'display_name', getattr(provider, 'name', 'provider'))).strip() or 'Provider'
  provider_key = _as_text(getattr(provider, 'name', provider_name)).lower().strip()
  error_text = _as_text(exc).strip()
  lowered = error_text.lower()

  if provider_key == 'opensubtitles':
    if auth_error:
      if 'incomplete' in lowered or 'missing' in lowered:
        return 'OpenSubtitles setup is incomplete. Enter username, password, and API key in Subtitle Suite settings.'
      return 'OpenSubtitles login failed. Use your OpenSubtitles username (not email), password, and API key.'
    if 'download limit' in lowered or 'no downloads left' in lowered:
      return 'OpenSubtitles download limit reached for today.'
    if '(429)' in lowered or 'too many requests' in lowered:
      return 'OpenSubtitles is temporarily rate limited. Please try again in a bit.'
    if '(503)' in lowered or 'service unavailable' in lowered:
      return 'OpenSubtitles is temporarily unavailable. Please try again in a bit.'
    if 'network error' in lowered:
      return 'OpenSubtitles network error. Check your connection and try again.'
    return 'OpenSubtitles request failed. Please check your credentials and try again.'

  if provider_key == 'subdl':
    if auth_error:
      return 'SubDL setup is incomplete. Enter a valid SubDL API key in Subtitle Suite settings.'
    if 'network error' in lowered:
      return 'SubDL network error. Check your connection and try again.'
    return '%s request failed.' % (provider_name)

  if provider_key == 'podnadpisi':
    if 'too-many-requests' in lowered or '(429)' in lowered:
      return 'Podnadpisi is temporarily rate limited. Please try again later.'
    if 'network error' in lowered:
      return 'Podnadpisi network error. Check your connection and try again.'
    return '%s request failed.' % (provider_name)

  if provider_key == 'bsplayer':
    if 'network error' in lowered:
      return 'BSPlayer network error. Check your connection and try again.'
    return '%s request failed.' % (provider_name)

  if auth_error:
    return '%s credentials are incomplete or invalid.' % (provider_name)
  if 'network error' in lowered:
    return '%s network error. Check your connection and try again.' % (provider_name)
  return '%s request failed.' % (provider_name)

def _is_download_provider_runtime_disabled(provider_name):
  key = _as_text(provider_name).lower().strip()
  if not key:
    return False
  return bool(DOWNLOAD_PROVIDER_RUNTIME_DISABLED.get(key))

def _disable_download_provider_for_session(provider_name):
  key = _as_text(provider_name).lower().strip()
  if not key:
    return
  if DOWNLOAD_PROVIDER_RUNTIME_DISABLED.get(key):
    return
  DOWNLOAD_PROVIDER_RUNTIME_DISABLED[key] = True
  _log('download provider temporarily disabled for current run: %s' % (key), LOG_WARNING)

def _configured_download_provider_names():
  names = []
  if _is_opensubtitles_enabled():
    names.append('OpenSubtitles')
  if _is_podnadpisi_enabled():
    names.append('Podnadpisi')
  if _is_subdl_enabled():
    names.append('SubDL')
  if _is_bsplayer_enabled():
    names.append('BSPlayer')
  return names

def _download_results_cache_file():
  return os.path.join(__profile__, 'download_results_cache.json')

def _serialize_download_result_for_cache(result):
  return {
    'provider': _as_text(result.get('provider', '')),
    'provider_key': _as_text(result.get('provider_key', '')).lower(),
    'file_id': _as_text(result.get('file_id', '')),
    'download_url': _as_text(result.get('download_url', '')),
    'language': _as_text(result.get('language', '')),
    'release_name': _as_text(result.get('release_name', '')),
    'hearing_impaired': bool(result.get('hearing_impaired')),
    'hash_match': bool(result.get('hash_match')),
    'from_trusted': bool(result.get('from_trusted')),
    'ai_translated': bool(result.get('ai_translated')),
    'machine_translated': bool(result.get('machine_translated')),
    'provider_score': int(result.get('provider_score', 0)),
    'download_count': int(result.get('download_count', 0)),
    'sync_tier': _as_text(result.get('sync_tier', 'unknown')).lower(),
    'sync_score': int(result.get('sync_score', 0)),
    'similarity_score': int(result.get('similarity_score', 0)),
    'rank_score': int(result.get('rank_score', 0)),
  }

def _save_download_results_cache(payload):
  cache_path = _download_results_cache_file()
  try:
    return _write_text_file(cache_path, json.dumps(payload))
  except Exception as exc:
    _log('download cache write failed: %s' % (exc), LOG_WARNING)
    return False

def _load_download_results_cache(token):
  cache_path = _download_results_cache_file()
  if not xbmcvfs.exists(cache_path):
    return None
  try:
    data = _read_binary_file(cache_path)
    payload = json.loads(_as_text(data))
  except Exception as exc:
    _log('download cache read failed: %s' % (exc), LOG_WARNING)
    return None

  if not isinstance(payload, dict):
    return None
  if _as_text(payload.get('token', '')) != _as_text(token):
    return None
  return payload

def _resolve_provider_for_cached_result(result):
  provider_key = _as_text(result.get('provider_key', '')).lower()
  if not provider_key:
    return None

  providers = get_enabled_subtitle_providers(_build_download_provider_config(), logger=_log)
  for provider in providers:
    if _as_text(provider.name).lower() != provider_key:
      continue
    try:
      provider.validate_config()
    except Exception:
      return None
    return provider
  return None

def _get_ready_download_providers():
  if not _is_subtitle_download_enabled():
    raise RuntimeError(__language__(33172))

  providers = get_enabled_subtitle_providers(_build_download_provider_config(), logger=_log)
  if len(providers) == 0:
    raise RuntimeError(__language__(33173))

  ready = []
  auth_errors = 0
  last_auth_message = ''
  for provider in providers:
    if _is_download_provider_runtime_disabled(provider.name):
      continue
    try:
      provider.validate_config()
      ready.append(provider)
    except ProviderAuthError as exc:
      auth_errors += 1
      last_auth_message = _format_download_provider_user_message(provider, exc, auth_error=True)
      _log('download provider config invalid (%s): %s' % (provider.name, exc), LOG_WARNING)
      _notify_download_provider_warning_once(provider.name, last_auth_message)
    except Exception as exc:
      _log('download provider validation failed (%s): %s' % (provider.name, exc), LOG_WARNING)

  if len(ready) == 0:
    if auth_errors > 0:
      raise RuntimeError(last_auth_message or __language__(33223))
    raise RuntimeError(__language__(33173))
  return ready

def _remaining_deadline_seconds(deadline_at):
  if deadline_at is None:
    return None
  return max(0.0, float(deadline_at) - time.monotonic())

def _apply_provider_deadline(provider, deadline_at):
  remaining = _remaining_deadline_seconds(deadline_at)
  if remaining is None:
    return None
  if remaining <= 0:
    raise RuntimeError(LUCKY_TIMEOUT_TOKEN)
  original_timeout = getattr(provider, 'timeout_seconds', None)
  if original_timeout is not None:
    provider.timeout_seconds = min(float(original_timeout), remaining)
  return original_timeout

def _restore_provider_timeout(provider, original_timeout):
  if original_timeout is None:
    return
  try:
    provider.timeout_seconds = original_timeout
  except Exception:
    pass

def _search_download_results(context, language_code, progress=None):
  providers = _get_ready_download_providers()
  max_results = _get_download_max_results()
  candidate_limit = max(120, max_results * 3)
  _log(
    'download search start: language=%s query=%s imdb=%s year=%s season=%s episode=%s providers=%s'
    % (
      _as_text(language_code),
      _as_text(context.get('query', '')),
      _as_text(context.get('imdb_id', '')),
      _as_text(context.get('year', '')),
      _as_text(context.get('season', '')),
      _as_text(context.get('episode', '')),
      ', '.join([_as_text(getattr(provider, 'display_name', provider.name)) for provider in providers])
    ),
    LOG_INFO
  )

  aggregated = []
  auth_failures = 0
  request_failures = 0
  last_auth_message = ''
  last_request_message = ''
  deadline_at = context.get('deadline_at')

  action_context = _get_action_video_context()
  pending_jobs = []
  search_started = time.monotonic()
  last_progress = 0.0

  def _cache_key(provider):
    provider_key = _as_text(getattr(provider, 'name', 'provider')).lower()
    return search_cache_key(provider_key, context, _as_text(language_code), candidate_limit)

  def _provider_search_worker(provider, cache_key):
    def _operation(cancel_event):
      started_at = time.monotonic()
      original_timeout = None
      try:
        if cancel_event.is_set():
          raise JobCancelled()
        original_timeout = _apply_provider_deadline(provider, deadline_at)
        search_context = dict(context, cancel_event=cancel_event)
        results = provider.search(search_context, language_code, candidate_limit)
        if cancel_event.is_set():
          raise JobCancelled()
        return {'provider': provider, 'cache_key': cache_key, 'results': results, 'started_at': started_at}
      finally:
        _restore_provider_timeout(provider, original_timeout)
    return CancellableJob(_operation).start()

  # A cached result is available immediately.  Fresh provider searches start
  # together, rather than making a slow provider delay the others.
  for provider in providers:
    cache_key = _cache_key(provider)
    if cache_key in action_context.provider_search_results:
      results = action_context.provider_search_results[cache_key]
      aggregated.extend(results)
      _log_timing('provider_query', time.monotonic(), 'provider=%s language=%s status=cache_hit' % (provider.name, language_code))
      continue
    pending_jobs.append((provider, _provider_search_worker(provider, cache_key)))

  while pending_jobs:
    now = time.monotonic()
    if now - last_progress >= 0.2:
      last_progress = now
      heading = context.get('search_reason') or ('Searching for %s subtitles...' % _language_display_name(language_code))
      waiting_for = ' | '.join(_as_text(getattr(provider, 'display_name', provider.name)) for provider, _ in pending_jobs)
      _progress_update(progress, 20, heading, '%s | %ds elapsed' % (waiting_for, int(now - search_started)))
      _keep_translation_awake()
    if _remaining_deadline_seconds(deadline_at) is not None and _remaining_deadline_seconds(deadline_at) <= 0:
      for _, job in pending_jobs:
        job.cancel()
      raise RuntimeError(LUCKY_TIMEOUT_TOKEN)

    try:
      if progress is not None and progress.iscanceled():
        for _, job in pending_jobs:
          job.cancel()
        raise JobCancelled(__language__(33072))
    except RuntimeError:
      raise
    except Exception:
      pass

    completed = []
    for provider, job in pending_jobs:
      if job.is_done():
        completed.append((provider, job))

    if len(completed) == 0:
      pending_jobs[0][1].wait(0.05)
      continue

    for provider, job in completed:
      pending_jobs.remove((provider, job))
      provider_status = 'ok'
      started_at = time.monotonic()
      try:
        outcome = job.get_result()
        started_at = outcome.get('started_at', started_at)
        results = outcome.get('results') or []
        action_context.provider_search_results[outcome['cache_key']] = results
        aggregated.extend(results)
        _log('download provider results (%s): %d' % (_as_text(getattr(provider, 'display_name', provider.name)), len(results)), LOG_INFO)
      except JobCancelled:
        provider_status = 'cancelled'
      except RuntimeError as exc:
        if _as_text(exc) == LUCKY_TIMEOUT_TOKEN:
          for _, pending_job in pending_jobs:
            pending_job.cancel()
          raise
        provider_status = 'runtime_error'
        request_failures += 1
        last_request_message = _format_download_provider_user_message(provider, exc, auth_error=False)
        _log('download provider runtime failure (%s): %s' % (provider.name, exc), LOG_WARNING)
      except ProviderAuthError as exc:
        provider_status = 'auth_error'
        auth_failures += 1
        last_auth_message = _format_download_provider_user_message(provider, exc, auth_error=True)
        _log('download provider auth failed (%s): %s' % (provider.name, exc), LOG_WARNING)
        _notify_download_provider_warning_once(provider.name, last_auth_message)
      except ProviderRequestError as exc:
        provider_status = 'request_error'
        request_failures += 1
        last_request_message = _format_download_provider_user_message(provider, exc, auth_error=False)
        _log('download provider request failed (%s): %s' % (provider.name, exc), LOG_WARNING)
        provider_key = _as_text(getattr(provider, 'name', '')).lower().strip()
        exc_text = _as_text(exc).lower()
        if provider_key == 'bsplayer' and ('timed out' in exc_text or 'timeout' in exc_text or 'network error' in exc_text):
          _disable_download_provider_for_session(provider.name)
      except Exception as exc:
        provider_status = 'unexpected_error'
        request_failures += 1
        last_request_message = _format_download_provider_user_message(provider, exc, auth_error=False)
        _log('download provider failure (%s): %s' % (provider.name, exc), LOG_WARNING)
      finally:
        _log_timing('provider_query', started_at, 'provider=%s language=%s status=%s' % (provider.name, language_code, provider_status))

  if len(aggregated) == 0:
    if auth_failures > 0 and auth_failures == len(providers):
      raise RuntimeError(last_auth_message or __language__(33181))
    if request_failures > 0 and request_failures == len(providers):
      raise RuntimeError(last_request_message or __language__(33182))
    return []

  deduped = []
  seen = {}
  for item in aggregated:
    key = '%s:%s' % (_as_text(item.get('provider_key', 'provider')).lower(), _as_text(item.get('file_id', '')))
    if key in seen:
      continue
    seen[key] = True
    deduped.append(item)

  return _rank_download_results(context.get('video_basename', ''), language_code, deduped)[:max_results]

class SubtitleLanguageMismatch(RuntimeError):
  pass


def _russian_subtitle_has_language_mismatch(raw):
  if isinstance(raw, bytes):
    if raw.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff')):
      raw = raw.decode('utf-32', errors='replace')
    elif raw.startswith((b'\xff\xfe', b'\xfe\xff')):
      raw = raw.decode('utf-16', errors='replace')
    else:
      try:
        raw = raw.decode('utf-8-sig')
      except UnicodeDecodeError:
        raw = raw.decode('cp1251', errors='replace')
  if not raw:
    return False
  try:
    subtitles = _load_pysubs2().SSAFile.from_string(raw, format_='srt')
  except Exception:
    return False

  russian = other = 0
  for cue in subtitles:
    text = _normalize_subtitle_preview_text(cue.plaintext)
    if _is_non_dialogue_cue(text):
      continue
    if re.search(r'[\u0400-\u052f]', text):
      russian += 1
    elif sum(character.isalpha() for character in text) >= 8:
      other += 1
  # Allow isolated foreign dialogue and lyrics in otherwise Russian subtitles.
  return other >= 12 and other >= 0.40 * (russian + other)


def _write_download_payload_to_target(context, language_code, selected_result, validate_candidate=None, progress=None):
  provider = selected_result.get('_provider_ref')
  if provider is None:
    provider = _resolve_provider_for_cached_result(selected_result)
  if provider is None:
    raise RuntimeError(__language__(33193))

  original_timeout = _apply_provider_deadline(provider, context.get('deadline_at'))
  try:
    if progress is None:
      payload = provider.download(selected_result)
    else:
      started = time.monotonic()
      def poll_download():
        _progress_update(progress, 45, 'Downloading %s subtitles...' % _as_text(language_code).upper(),
                         '%s%ds elapsed' % ((context.get('search_reason') + ' | ') if context.get('search_reason') else '',
                                               int(time.monotonic() - started)))
        _keep_translation_awake()
      poll_download()
      job = CancellableJob(lambda cancel_event: provider.download(selected_result)).start()
      payload = _wait_for_network_job(job, progress, __language__(33072), on_poll=poll_download)
  finally:
    _restore_provider_timeout(provider, original_timeout)
  data = payload.get('content_bytes')
  if data is None:
    raise RuntimeError(__language__(33193))
  if not isinstance(data, bytes):
    data = _to_utf8_bytes(data)

  target_language = _canonicalize_language_code(language_code) or language_code.lower()
  if target_language == 'ru' and _russian_subtitle_has_language_mismatch(data):
    raise SubtitleLanguageMismatch('Download rejected because it contains substantial non-Russian dialogue.')

  temp_subtitle = os.path.join(__temp__, '%s.srt' % (str(uuid.uuid4())))
  try:
    with open(temp_subtitle, 'wb') as file_handle:
      file_handle.write(data)
  except Exception as exc:
    _log('download temp write failed: %s' % (exc), LOG_WARNING)
    raise RuntimeError(__language__(33193))

  safe_video_basename = _normalize_video_basename(context.get('video_basename', ''), fallback='subtitle')
  target_path = os.path.join(context['video_dir'], '%s.%s.srt' % (safe_video_basename, target_language))
  try:
    _progress_update(progress, 65, 'Preparing downloaded subtitles...')
    if progress is not None and progress.iscanceled():
      raise JobCancelled()
    if validate_candidate is not None:
      try:
        if not validate_candidate(temp_subtitle):
          return ''
      except JobCancelled:
        raise
      except Exception as exc:
        _log('download timing check failed: %s' % exc, LOG_WARNING)
        raise RuntimeError('Timing check failed. Try another subtitle.') from exc
    # A timing check owns its own dialog and can replace the download dialog.
    if validate_candidate is None:
      _progress_update(progress, 85, 'Saving downloaded subtitles...')
    _replace_file_with_dualsubs_backup(temp_subtitle, target_path, backup_existing=True)
    return target_path
  except JobCancelled:
    raise
  except Exception as exc:
    if str(exc).startswith('Timing check failed.'):
      raise
    _log('download target write failed: path=%s error=%s' % (target_path, exc), LOG_WARNING)
    raise RuntimeError(__language__(33180))
  finally:
    try:
      if xbmcvfs.exists(temp_subtitle):
        xbmcvfs.delete(temp_subtitle)
    except Exception:
      pass

def _notify_top_download_candidate(results):
  if len(results) == 0:
    return
  top_result = results[0]
  top_tier = _as_text(top_result.get('sync_tier', 'unknown')).lower()
  top_release = _as_text(top_result.get('release_name', 'subtitle'))
  if top_tier == 'exact':
    _notify(__language__(33225) % (top_release), NOTIFY_INFO, timeout=3500)
  elif top_tier == 'likely':
    _notify(__language__(33226) % (top_release), NOTIFY_INFO, timeout=3500)
  _log(
    'download candidate top: tier=%s sync_score=%s rank=%s release=%s provider=%s' % (
      top_tier or 'unknown',
      int(top_result.get('sync_score', 0)),
      int(top_result.get('rank_score', 0)),
      top_release,
      _as_text(top_result.get('provider', 'provider'))
    ),
    LOG_INFO
  )

def _normalize_required_sync_tiers(required_tiers):
  allowed = []
  for tier in (required_tiers or []):
    normalized = _as_text(tier).lower().strip()
    if normalized in ['exact', 'likely', 'unknown'] and normalized not in allowed:
      allowed.append(normalized)
  return allowed

def _build_sync_tier_candidates(results, required_tiers=None, fallback_to_top=True):
  if not results:
    return []

  allowed = _normalize_required_sync_tiers(required_tiers)
  if len(allowed) == 0:
    return list(results)

  filtered = []
  for item in results:
    if _as_text(item.get('sync_tier', 'unknown')).lower() in allowed:
      filtered.append(item)

  if len(filtered) > 0:
    return filtered
  if fallback_to_top:
    return list(results)
  return []

def _is_fallback_title_compatible(video_basename, release_name):
  video_signature = _build_release_signature(video_basename)
  release_signature = _build_release_signature(release_name)
  video_title_tokens = set(video_signature.get('title_tokens', []))
  release_title_tokens = set(release_signature.get('title_tokens', []))

  if len(video_title_tokens) == 0 or len(release_title_tokens) == 0:
    return True

  overlap = len(video_title_tokens.intersection(release_title_tokens))
  if len(video_title_tokens) >= 3:
    if overlap < 2:
      return False
  elif overlap < 1:
    return False

  video_year = _as_text(video_signature.get('year', '')).strip()
  release_year = _as_text(release_signature.get('year', '')).strip()
  if video_year and release_year and video_year != release_year:
    return False

  return True

def _select_best_download_result(results, required_tiers=None, fallback_to_top=True):
  candidates = _build_sync_tier_candidates(results, required_tiers=required_tiers, fallback_to_top=fallback_to_top)
  if len(candidates) == 0:
    return None
  return candidates[0]

def _is_retryable_download_error(error):
  message = _as_text(error).lower()
  retry_tokens = [
    '(429)',
    '(500)',
    '(502)',
    '(503)',
    '(504)',
    'service unavailable',
    'temporarily unavailable',
    'timed out',
    'timeout',
    'network error',
    'connection reset',
    'connection aborted',
    'too many requests',
  ]
  for token in retry_tokens:
    if token in message:
      return True
  return False

def _interleave_download_candidates_by_provider(candidate_results):
  if not candidate_results:
    return []

  grouped = {}
  provider_order = []
  for item in candidate_results:
    provider_key = _as_text(item.get('provider_key') or item.get('provider') or 'provider').lower()
    if not provider_key:
      provider_key = 'provider'
    if provider_key not in grouped:
      grouped[provider_key] = []
      provider_order.append(provider_key)
    grouped[provider_key].append(item)

  ordered = []
  index = 0
  while True:
    appended = False
    for provider_key in provider_order:
      items = grouped.get(provider_key, [])
      if index < len(items):
        ordered.append(items[index])
        appended = True
    if not appended:
      break
    index += 1
  return ordered

def _download_best_result_for_language(
  video_dir,
  video_basename,
  language_code,
  language_label='',
  required_tiers=None,
  fallback_to_top=True,
  notify_errors=True,
  max_write_attempts=5,
  request_delay_seconds=0.0,
  max_provider_attempts=2,
  retry_delay_seconds=0.9,
  progress_callback=None,
  progress_label='',
  deadline_at=None,
  validate_candidate=None,
  excluded_candidates=(),
  progress=None,
  search_reason=''
):
  response = {
    'path': '',
    'result': None,
    'results': [],
    'rejected_candidates': [],
  }
  if not video_dir or not video_basename or not language_code:
    return response

  context = _build_download_context(video_dir, video_basename)
  context['deadline_at'] = deadline_at
  context['search_reason'] = search_reason
  normalized_language = _canonicalize_language_code(language_code) or _as_text(language_code).lower().strip()
  if not normalized_language:
    return response

  if not language_label:
    language_label = _language_display_name(normalized_language)

  if request_delay_seconds and request_delay_seconds > 0:
    remaining = _remaining_deadline_seconds(deadline_at)
    if remaining is not None and remaining <= 0:
      raise RuntimeError(LUCKY_TIMEOUT_TOKEN)
    try:
      delay_seconds = float(request_delay_seconds)
      if remaining is not None:
        delay_seconds = min(delay_seconds, remaining)
      time.sleep(delay_seconds)
    except Exception:
      pass
    if _remaining_deadline_seconds(deadline_at) is not None and _remaining_deadline_seconds(deadline_at) <= 0:
      raise RuntimeError(LUCKY_TIMEOUT_TOKEN)

  try:
    results = _search_download_results(context, normalized_language, progress=progress)
  except JobCancelled:
    raise
  except RuntimeError as exc:
    if _as_text(exc) == LUCKY_TIMEOUT_TOKEN:
      raise
    if notify_errors:
      _notify(_as_text(exc), NOTIFY_WARNING)
    _log('lucky download search failed for %s: %s' % (normalized_language, exc), LOG_WARNING)
    return response
  except Exception as exc:
    if notify_errors and not LUCKY_FLOW_ACTIVE:
      _notify(__language__(33193), NOTIFY_WARNING)
    _log('lucky download search unexpected failure for %s: %s' % (normalized_language, exc), LOG_WARNING)
    return response

  response['results'] = results
  if len(results) == 0:
    return response

  candidate_results = _build_sync_tier_candidates(results, required_tiers=required_tiers, fallback_to_top=fallback_to_top)
  if excluded_candidates:
    candidate_results = [item for item in candidate_results if
                         (item.get('provider_key'), item.get('file_id')) not in excluded_candidates]
  if len(candidate_results) == 0:
    return response
  if fallback_to_top:
    filtered_candidates = []
    for item in candidate_results:
      tier = _as_text(item.get('sync_tier', 'unknown')).lower()
      if tier != 'unknown':
        filtered_candidates.append(item)
        continue

      # Episode-only provider names such as 3x11_-_Title can skip the
      # filename filter when a real timing comparison is about to follow.
      release = _as_text(item.get('release_name', ''))
      prefix = re.match(r'^\s*(\d{1,2})[x\u0445](\d{1,3})(?!\d)', release, re.I)
      if validate_candidate and prefix and _extract_season_episode(video_basename) == tuple(
          part.zfill(2) for part in prefix.groups()):
        filtered_candidates.append(item)
        continue
      unknown_likelihood = int(item.get('unknown_match_likelihood', 0))
      if unknown_likelihood <= 0:
        unknown_eval = _unknown_match_likelihood_score(
          video_basename,
          _as_text(item.get('release_name', '')),
          similarity_score=int(item.get('similarity_score', 0))
        )
        unknown_likelihood = int(unknown_eval.get('score', 0))
        item['unknown_match_likelihood'] = unknown_likelihood

      # Keep unknown fallback candidates ordered by title-likelihood, but
      # skip clearly unrelated results before we attempt a download.
      if unknown_likelihood < 32:
        continue
      if (
        not _is_fallback_title_compatible(video_basename, _as_text(item.get('release_name', '')))
        and unknown_likelihood < 48
      ):
        continue
      filtered_candidates.append(item)
    candidate_results = filtered_candidates
    if len(candidate_results) == 0:
      _log(
        'lucky download rejected all fallback candidates: language=%s video=%s'
        % (normalized_language, video_basename),
        LOG_WARNING
      )
      return response
    candidate_results.sort(key=_download_candidate_sort_key)
  candidate_results = _interleave_download_candidates_by_provider(candidate_results)

  try:
    attempt_limit = int(max_write_attempts)
  except Exception:
    attempt_limit = 5
  if attempt_limit < 1:
    attempt_limit = 1
  attempt_limit = min(attempt_limit, len(candidate_results))
  try:
    provider_attempt_limit = int(max_provider_attempts)
  except Exception:
    provider_attempt_limit = 2
  if provider_attempt_limit < 1:
    provider_attempt_limit = 1
  provider_attempt_counts = {}
  global_attempt = 0

  for selected_result in candidate_results:
    if _remaining_deadline_seconds(deadline_at) is not None and _remaining_deadline_seconds(deadline_at) <= 0:
      raise RuntimeError(LUCKY_TIMEOUT_TOKEN)
    if global_attempt >= attempt_limit:
      break

    provider_key = _as_text(selected_result.get('provider_key') or selected_result.get('provider') or 'provider').lower()
    if not provider_key:
      provider_key = 'provider'
    provider_attempt_count = int(provider_attempt_counts.get(provider_key, 0))
    if provider_attempt_count >= provider_attempt_limit:
      continue
    provider_attempt_count += 1
    provider_attempt_counts[provider_key] = provider_attempt_count
    global_attempt += 1
    if progress_callback is not None:
      try:
        provider_name = _as_text(selected_result.get('provider', provider_key))
        release_name = _as_text(selected_result.get('release_name', 'subtitle'))
        short_release = release_name if len(release_name) <= 68 else ('%s...' % (release_name[:65]))
        if progress_label:
          progress_callback('%s: %s (%s)' % (progress_label, provider_name, short_release))
        else:
          progress_callback('%s (%s)' % (provider_name, short_release))
      except Exception:
        pass

    try:
      if progress is not None:
        target_path = _write_download_payload_to_target(
          context, normalized_language, selected_result, validate_candidate=validate_candidate, progress=progress
        )
      elif validate_candidate is None:
        target_path = _write_download_payload_to_target(context, normalized_language, selected_result)
      else:
        target_path = _write_download_payload_to_target(
          context, normalized_language, selected_result, validate_candidate=validate_candidate
        )
      if not target_path:
        response['rejected_candidates'].append((selected_result.get('provider_key'), selected_result.get('file_id')))
        _log('lucky rejected candidate after timing check: %s' % selected_result.get('release_name', ''), LOG_INFO)
        continue
      response['path'] = target_path
      response['result'] = selected_result
      _log(
        'lucky download selected: language=%s provider=%s tier=%s sync_score=%s release=%s path=%s'
        % (
          normalized_language,
          _as_text(selected_result.get('provider', provider_key)),
          _as_text(selected_result.get('sync_tier', 'unknown')).lower(),
          int(selected_result.get('sync_score', 0)),
          _as_text(selected_result.get('release_name', 'subtitle')),
          target_path
        ),
        LOG_INFO
      )
      return response
    except JobCancelled:
      raise
    except SubtitleLanguageMismatch as exc:
      response['rejected_candidates'].append((selected_result.get('provider_key'), selected_result.get('file_id')))
      _log('lucky rejected candidate: %s (%s)' % (selected_result.get('release_name', ''), exc), LOG_WARNING)
      continue
    except RuntimeError as exc:
      _log(
        'lucky download write failed for %s attempt=%d/%d provider=%s release=%s error=%s'
        % (
          normalized_language,
          global_attempt,
          attempt_limit,
          _as_text(selected_result.get('provider', 'provider')),
          _as_text(selected_result.get('release_name', 'subtitle')),
          exc
        ),
        LOG_WARNING
      )
      if _is_retryable_download_error(exc):
        try:
          time.sleep(float(retry_delay_seconds) * float(provider_attempt_count))
        except Exception:
          pass
      continue
    except Exception as exc:
      _log(
        'lucky download unexpected write failure for %s attempt=%d/%d provider=%s release=%s error=%s'
        % (
          normalized_language,
          global_attempt,
          attempt_limit,
          _as_text(selected_result.get('provider', 'provider')),
          _as_text(selected_result.get('release_name', 'subtitle')),
          exc
        ),
        LOG_WARNING
      )
      if _is_retryable_download_error(exc):
        try:
          time.sleep(float(retry_delay_seconds) * float(provider_attempt_count))
        except Exception:
          pass
      continue

  if notify_errors and not LUCKY_FLOW_ACTIVE:
    _notify(__language__(33193), NOTIFY_WARNING)
  return response

def _pick_best_exact_local_language_match(video_dir, video_basename, language_code):
  matches = _find_subtitle_matches(video_dir, video_basename, language_code, strict=True)
  if len(matches) == 0:
    return ''

  matches.sort(key=lambda item: (len(os.path.basename(item)), os.path.basename(item).lower()))
  return matches[0]

def _pick_best_local_likely_language_match(video_dir, video_basename, language_code):
  target_language = _canonicalize_language_code(language_code)
  if not target_language:
    return ''

  candidates = []
  for path in _list_srt_files(video_dir, include_generated=False):
    detected = _canonicalize_language_code(_detect_language_from_filename(path))
    if not detected:
      detected = _canonicalize_language_code(_detect_language_from_content(path))
    if detected != target_language:
      continue

    release_name = os.path.splitext(os.path.basename(path))[0]
    sync_eval = _evaluate_download_sync_likelihood(video_basename, release_name, {})
    tier = _as_text(sync_eval.get('tier', 'unknown')).lower()
    if tier not in ['exact', 'likely']:
      continue
    sync_score = int(sync_eval.get('score', 0))
    similarity = _release_similarity_score(video_basename, release_name)
    candidates.append((path, tier, sync_score, similarity))

  if len(candidates) == 0:
    return ''

  candidates.sort(
    key=lambda item: (
      -int(SYNC_TIER_PRIORITY.get(item[1], 0)),
      -int(item[2]),
      -int(item[3]),
      len(os.path.basename(item[0])),
      os.path.basename(item[0]).lower()
    )
  )
  return candidates[0][0]

def _pick_best_local_any_language_match(video_dir, language_code):
  target_language = _canonicalize_language_code(language_code)
  if not target_language:
    return ''

  candidates = []
  for path in _list_srt_files(video_dir, include_generated=False):
    detected = _canonicalize_language_code(_detect_language_from_filename(path))
    if not detected:
      detected = _canonicalize_language_code(_detect_language_from_content(path))
    if detected != target_language:
      continue
    candidates.append(path)

  if len(candidates) == 0:
    return ''
  candidates.sort(key=lambda item: (len(os.path.basename(item)), os.path.basename(item).lower()))
  return candidates[0]

def _collect_lucky_unknown_candidates(video_dir, video_basename, language_code, max_candidates=3, deadline_at=None,
                                      progress=None, search_reason='', excluded_candidates=()):
  if not video_dir or not video_basename or not language_code:
    return []

  context = _build_download_context(video_dir, video_basename)
  context['deadline_at'] = deadline_at
  context['search_reason'] = search_reason
  normalized_language = _canonicalize_language_code(language_code) or _as_text(language_code).lower().strip()
  if not normalized_language:
    return []

  try:
    results = _search_download_results(context, normalized_language, progress=progress)
  except JobCancelled:
    raise
  except RuntimeError as exc:
    if _as_text(exc) == LUCKY_TIMEOUT_TOKEN:
      raise
    _log('lucky unknown candidate search failed for %s: %s' % (normalized_language, exc), LOG_WARNING)
    return []
  except Exception as exc:
    _log('lucky unknown candidate search unexpected failure for %s: %s' % (normalized_language, exc), LOG_WARNING)
    return []

  unknown_candidates = []
  seen_release = set()
  for item in results:
    tier = _as_text(item.get('sync_tier', 'unknown')).lower()
    if tier in ['exact', 'likely']:
      continue

    if (item.get('provider_key'), item.get('file_id')) in excluded_candidates:
      continue

    release_name = _as_text(item.get('release_name', '')).strip()
    provider_name = _as_text(item.get('provider', '')).strip()
    dedupe_key = '%s::%s' % (provider_name.lower(), release_name.lower())
    if dedupe_key in seen_release:
      continue
    seen_release.add(dedupe_key)

    candidate = dict(item)
    candidate['risk_reason'] = candidate.get('sync_reason') or __language__(33284)
    unknown_candidates.append(candidate)
    if len(unknown_candidates) >= max(1, max_candidates):
      break
  return unknown_candidates

def _lucky_search_reason(slot, results=False):
  label = slot.get('label') or slot.get('code', '').upper()
  if slot.get('timing') == 'wrong_language':
    reason = 'The %s file contains a different language.' % label
  elif slot.get('unsynced_path') or slot.get('rejected_candidates') or slot.get('timing') == 'unverified':
    reason = 'No reliably synced %s subtitle found.' % label
  else:
    reason = 'No %s subtitle in this folder.' % label
  return reason + (' Choose a subtitle to try; timing is not verified yet.' if results else ' Searching online...')

def _prompt_lucky_unknown_candidate(slot_label, candidates, video_basename='', reason=''):
  if not candidates:
    return None

  enriched = []
  for item in candidates:
    candidate = dict(item)
    risk_reason = candidate.get('sync_reason') or _as_text(candidate.get('risk_reason', '')).strip() or __language__(33284)
    candidate['display_extra_line'] = risk_reason
    enriched.append(candidate)

  try:
    selected_index = _select_download_result_with_custom_window(
      enriched,
      _as_text(slot_label) or '?',
      _as_text(video_basename) or '',
      reason=reason or ('No reliable %s match. Choose a subtitle to try.' % slot_label)
    )
  except Exception as exc:
    _log('lucky unknown picker failed, falling back to simple selector (%s)' % (exc), LOG_WARNING)
    selected_index = -1

  if selected_index is None:
    return None

  try:
    selected_index = int(selected_index)
  except Exception:
    _log('lucky unknown picker returned invalid index: %s' % (_as_text(selected_index)), LOG_WARNING)
    return None

  if selected_index < 0 or selected_index >= len(enriched):
    return None
  return enriched[selected_index]

def _download_lucky_selected_candidate(video_dir, video_basename, slot, selected_candidate, deadline_at=None, progress=None):
  if not selected_candidate:
    return ''
  context = _build_download_context(video_dir, video_basename)
  context['deadline_at'] = deadline_at
  language_code = _canonicalize_language_code(slot.get('code', ''))
  if not language_code:
    return ''
  try:
    target_path = _write_download_payload_to_target(context, language_code, selected_candidate, progress=progress)
    return target_path
  except SubtitleLanguageMismatch:
    raise
  except JobCancelled:
    raise
  except RuntimeError as exc:
    if _as_text(exc) == LUCKY_TIMEOUT_TOKEN:
      raise
    _log(
      'lucky risky candidate download failed: language=%s release=%s provider=%s error=%s'
      % (
        language_code,
        _as_text(selected_candidate.get('release_name', 'subtitle')),
        _as_text(selected_candidate.get('provider', 'provider')),
        exc
      ),
      LOG_WARNING
    )
    return ''
  except Exception as exc:
    _log(
      'lucky risky candidate download failed: language=%s release=%s provider=%s error=%s'
      % (
        language_code,
        _as_text(selected_candidate.get('release_name', 'subtitle')),
        _as_text(selected_candidate.get('provider', 'provider')),
        exc
      ),
      LOG_WARNING
    )
    return ''

def _offer_lucky_recovery_actions(missing_text):
  missing_label = _as_text(missing_text).strip() or 'subtitle'
  selected = __msg_box__.select(
    'Could not prepare %s. What next?' % missing_label,
    [
      __language__(33298),
      __language__(33299),
      __language__(33133),
    ]
  )
  if selected == 0:
    _run_manual_download_action()
  elif selected == 1:
    _run_manual_translation_action()

def _find_embedded_english_reference():
  from resources.lib.embedded_subtitles import extract_english_reference
  action_context = _get_action_video_context()
  if hasattr(action_context, 'embedded_english_reference'):
    return action_context.embedded_english_reference
  result = ''
  track_found = False
  video = _current_video_file_path()
  if video and os.path.isfile(video):
    progress = _create_lucky_progress()
    state = [(0, 'Preparing embedded English subtitles for SmartSync...', '')]
    started = time.monotonic()
    last_update = [0.0]
    def report(percent, message, detail=''):
      state[0] = (percent, message, detail)
    def poll(force=False):
      now = time.monotonic()
      if not force and now - last_update[0] < 0.2:
        return
      last_update[0] = now
      percent, message, detail = state[0]
      elapsed = '%ds elapsed' % int(now - started)
      _progress_update(progress, percent, message, '%s | %s' % (detail, elapsed) if detail else elapsed)
      _keep_translation_awake()
    poll(force=True)
    try:
      tools = xbmcvfs.translatePath('special://home/addons/tools.ffmpeg-tools/bin')
      job = CancellableJob(lambda cancel_event: extract_english_reference(
        video, os.path.join(__profile__, 'embedded_references'), tools, cancel_event,
        progress_callback=report, return_details=True
      )).start()
      details = _wait_for_network_job(job, progress, __language__(33072), on_poll=poll)
      if isinstance(details, dict):
        result = details.get('path', '')
        track_found = bool(details.get('track_found'))
        if details.get('error'):
          _log('embedded English track found but sampled extraction failed: %s' % details.get('error'), LOG_WARNING)
      else:
        result = details or ''
        track_found = bool(result)
      poll(force=True)
    except JobCancelled:
      raise
    except Exception as exc:
      _log('embedded English reference unavailable: %s' % exc, LOG_WARNING)
    finally:
      _close_progress(progress)
  action_context.embedded_english_reference = result
  action_context.embedded_english_track_found = track_found
  if result:
    windows = _embedded_reference_windows(result)
    _log('lucky using embedded English reference: %s%s' % (
      result, ' (%d quick samples)' % len(windows) if windows else ''
    ), LOG_INFO)
  return result


def _extract_full_embedded_english():
  from resources.lib.embedded_subtitles import extract_full_english
  video = _current_video_file_path()
  progress = _create_lucky_progress()
  state = [(0, 'Preparing English subtitle...', '')]
  started = time.monotonic()
  def report(percent, message, detail=''):
    state[0] = (percent, message, detail)
  def poll():
    percent, message, detail = state[0]
    elapsed = '%ds elapsed' % int(time.monotonic() - started)
    _progress_update(progress, percent, message, '%s | %s' % (detail, elapsed) if detail else elapsed)
    _keep_translation_awake()
  try:
    tools = xbmcvfs.translatePath('special://home/addons/tools.ffmpeg-tools/bin')
    job = CancellableJob(lambda cancel_event: extract_full_english(
      video, os.path.join(__profile__, 'embedded_references'), tools, cancel_event, report
    )).start()
    return _wait_for_network_job(job, progress, __language__(33072), on_poll=poll)
  except JobCancelled:
    return ''
  except Exception as exc:
    _log('full embedded subtitle extraction failed: %s' % exc, LOG_WARNING)
    __msg_box__.ok(__scriptname__, 'Could not extract the English subtitle: %s' % exc)
    return ''
  finally:
    _close_progress(progress)


def _complete_embedded_subtitle(path):
  if (path and os.path.dirname(path) == os.path.join(__profile__, 'embedded_references')
      and path.endswith('.en.srt') and not path.endswith('.full.en.srt')):
    return _extract_full_embedded_english()
  return path


def _find_lucky_english_reference(
  video_dir,
  video_basename,
  request_delay_seconds=0.0,
  allow_unknown_download=False,
  allow_unknown_local=False,
  progress_callback=None,
  deadline_at=None
):
  result = {
    'path': '',
    'tier': '',
    'origin': '',
  }
  if not video_dir or not video_basename:
    return result

  embedded = _find_embedded_english_reference()
  if embedded:
    return {'path': embedded, 'tier': 'embedded', 'origin': 'embedded'}

  action_context = _get_action_video_context()
  if getattr(action_context, 'embedded_english_track_found', False):
    # Do not silently substitute an unrelated downloaded .en.srt when the
    # movie has an English track but its samples could not be read.
    _log('embedded English track is present but unavailable; skipping external English preview', LOG_WARNING)
    return {'path': '', 'tier': '', 'origin': 'embedded_unavailable'}

  exact_local = _pick_best_exact_local_language_match(video_dir, video_basename, 'en')
  if exact_local:
    result['path'] = exact_local
    result['tier'] = 'exact'
    result['origin'] = 'local_exact'
    return result

  if _is_lucky_allow_english_likely():
    likely_local = _pick_best_local_likely_language_match(video_dir, video_basename, 'en')
    if likely_local:
      result['path'] = likely_local
      result['tier'] = 'likely'
      result['origin'] = 'local_likely'
      return result

  if _is_lucky_download_enabled():
    required_tiers = ['exact']
    if _is_lucky_allow_english_likely():
      required_tiers.append('likely')
    if allow_unknown_download:
      required_tiers.append('unknown')

    progress = _create_lucky_progress()
    try:
      _progress_update(progress, 5, 'Finding English subtitles...')
      downloaded = _download_best_result_for_language(
        video_dir, video_basename, 'en', language_label='English',
        required_tiers=required_tiers, fallback_to_top=False, notify_errors=False,
        max_write_attempts=4, request_delay_seconds=request_delay_seconds,
        max_provider_attempts=2, retry_delay_seconds=0.95, deadline_at=deadline_at,
        progress_callback=progress_callback, progress_label='English reference', progress=progress,
        search_reason='Looking for an English timing reference for SmartSync...'
      )
    finally:
      _close_progress(progress)
    if downloaded.get('path'):
      selected_result = downloaded.get('result') or {}
      selected_tier = _as_text(selected_result.get('sync_tier', 'unknown')).lower()
      if selected_tier not in ['exact', 'likely', 'unknown']:
        selected_tier = 'unknown'
      result['path'] = downloaded['path']
      result['tier'] = selected_tier
      result['origin'] = 'download_%s' % (selected_tier)
      return result

  if allow_unknown_local:
    local_any = _pick_best_local_any_language_match(video_dir, 'en')
    if local_any:
      result['path'] = local_any
      result['tier'] = 'unknown'
      result['origin'] = 'local_unknown'
      return result

  return result

def _assess_subtitle_pair_mismatch(reference_path, target_path):
  reference_subs = None
  target_subs = None
  reference_local = ''
  target_local = ''
  try:
    reference_subs, reference_local = _load_subtitle_for_processing(reference_path)
    target_subs, target_local = _load_subtitle_for_processing(target_path)
    return smartsync.assess_pair(reference_subs, target_subs)
  except Exception as exc:
    _log('lucky mismatch assessment failed: ref=%s target=%s error=%s' % (reference_path, target_path, exc), LOG_WARNING)
    return {}
  finally:
    if reference_local:
      xbmcvfs.delete(reference_local)
    if target_local:
      xbmcvfs.delete(target_local)

def _run_lucky_smartsync_to_reference(reference_path, target_path, force_apply=False, analysis=None):
  response = {
    'applied': False,
    'path': target_path,
    'persisted': False,
    'temp_paths': [],
    'timing': 'unverified',
  }
  if not reference_path or not target_path:
    return response
  if reference_path.lower() == target_path.lower():
    return response

  try:
    local_result = analysis if analysis is not None else _analyze_lucky_timing(reference_path, target_path)
    if local_result.get('same_dialogue'):
      response['timing'] = 'wrong_language'
      return response
    raw_sections = local_result.get('raw_sections', {})
    response['preview_ms'] = raw_sections.get('preview_ms', 0)
    if raw_sections:
      if raw_sections['verified'] and not _lucky_correction_is_verified(local_result):
        response['timing'] = 'aligned'
        return response
      if not _lucky_correction_is_verified(local_result):
        return response
      force_apply = True
    if not (force_apply or local_result.get('fps_applied') or local_result.get('trimmed_opening_cues')
            or _assess_subtitle_pair_mismatch(reference_path, target_path).get('likely_mismatch')):
      if not local_result.get('low_confidence'):
        response['timing'] = 'aligned'
      _log('lucky smart sync skipped: mismatch not detected (ref=%s target=%s)' % (reference_path, target_path), LOG_INFO)
      return response
    chosen_result = local_result
    if local_result.get('low_confidence'):
      _log(
        'lucky smart sync local low confidence: ref=%s target=%s confidence=%.3f median=%s p90=%s knot_span_ms=%s' % (
          reference_path,
          target_path,
          local_result.get('confidence', 0.0),
          local_result.get('median_error_ms', ''),
          local_result.get('p90_error_ms', ''),
          local_result.get('knot_span_ms', ''),
        ),
        LOG_WARNING
      )
      try:
        ai_result = _run_smart_sync_ai(reference_path, target_path)
      except JobCancelled:
        raise
      except Exception as ai_exc:
        _log('lucky smart sync ai fallback failed: ref=%s target=%s error=%s' % (reference_path, target_path, ai_exc), LOG_WARNING)
        ai_result = None
      if ai_result is None or ai_result.get('low_confidence'):
        return response
      chosen_result = ai_result

    sync_apply = _save_synced_subtitle_as_new_file(target_path, chosen_result['synced_subs'], automatic=True)
  except JobCancelled:
    raise
  except Exception as exc:
    _log('lucky smart sync failed: ref=%s target=%s error=%s' % (reference_path, target_path, exc), LOG_WARNING)
    return response

  response['applied'] = True
  response['timing'] = 'synced'
  response['path'] = sync_apply.get('play_path') or target_path
  response['persisted'] = bool(sync_apply.get('persisted'))
  if sync_apply.get('temp_path'):
    response['temp_paths'].append(sync_apply.get('temp_path'))
  _log('lucky smart sync applied: ref=%s target=%s output=%s persisted=%s' % (reference_path, target_path, response['path'], response['persisted']), LOG_INFO)
  return response


def _analyze_lucky_timing(reference_path, target_path):
  progress = _create_smart_sync_progress()
  try:
    return _run_smart_sync_local(reference_path, target_path, progress=progress, prefer_simple_alignment=True)
  finally:
    _close_progress(progress)


def _lucky_correction_is_verified(analysis):
  raw = analysis.get('raw_sections', {})
  corrected = analysis.get('synced_sections', {})
  return (not analysis.get('low_confidence') and corrected.get('verified') and
          (corrected['score'] >= raw.get('score', 0) + 0.04 or
           analysis.get('trimmed_opening_cues') or analysis.get('edit_cut_ms') is not None))

def _run_download_for_language(video_dir, video_basename, language_code, language_label='', excluded_candidates=()):
  if not video_dir or not video_basename:
    _notify(__language__(33175), NOTIFY_WARNING)
    return None

  context = _build_download_context(video_dir, video_basename)
  if not language_label:
    language_label = (language_code or '').upper()

  progress = xbmcgui.DialogProgress()
  try:
    search_line = __language__(33187) % (language_label)
    progress.create(__scriptname__, search_line)
    provider_names = _configured_download_provider_names()
    if len(provider_names) > 0:
      _progress_update(progress, 5, search_line, '%s: %s' % (__language__(33227), ' | '.join(provider_names)))
    results = _search_download_results(context, language_code, progress=progress)
  except RuntimeError as exc:
    _close_progress(progress)
    _notify(_as_text(exc), NOTIFY_WARNING)
    return None
  except Exception as exc:
    _close_progress(progress)
    _notify(__language__(33193), NOTIFY_WARNING)
    _log('download search failed for %s (%s)' % (language_code, exc), LOG_WARNING)
    return None

  _close_progress(progress)
  if excluded_candidates:
    results = [item for item in results if (item.get('provider_key'), item.get('file_id')) not in excluded_candidates]
    if not results:
      __msg_box__.ok(__scriptname__, 'No other %s download is available. The previous file did not match the English timing.' % language_label)
      return None
  if len(results) == 0:
    _notify(__language__(33177) % (language_label), NOTIFY_WARNING)
    return None

  _notify_top_download_candidate(results)
  selected = _select_download_result_with_custom_window(results, language_label, video_basename)

  if selected is None or selected < 0 or selected >= len(results):
    return None

  selected_result = results[selected]
  progress = xbmcgui.DialogProgress()
  try:
    progress.create(__scriptname__, __language__(33191))
    target_path = _write_download_payload_to_target(context, language_code, selected_result)
  except RuntimeError as exc:
    _close_progress(progress)
    _notify(_as_text(exc), NOTIFY_WARNING)
    return None
  except Exception as exc:
    _close_progress(progress)
    _notify(__language__(33193), NOTIFY_WARNING)
    _log('download write failed (%s)' % (exc), LOG_WARNING)
    return None

  _close_progress(progress)
  _notify(__language__(33190) % (os.path.basename(target_path)), NOTIFY_INFO)
  _log('downloaded subtitle: language=%s path=%s provider=%s' % (language_code, target_path, selected_result.get('provider')), LOG_INFO)
  return target_path

def _open_manual_download_results_browser(video_dir, video_basename, language_code, language_label):
  context = _build_download_context(video_dir, video_basename)
  if not language_label:
    language_label = (language_code or '').upper()

  progress = xbmcgui.DialogProgress()
  try:
    search_line = __language__(33187) % (language_label)
    progress.create(__scriptname__, search_line)
    provider_names = _configured_download_provider_names()
    if len(provider_names) > 0:
      _progress_update(progress, 5, search_line, '%s: %s' % (__language__(33227), ' | '.join(provider_names)))
    results = _search_download_results(context, language_code, progress=progress)
  except RuntimeError as exc:
    _close_progress(progress)
    _notify(_as_text(exc), NOTIFY_WARNING)
    return
  except Exception as exc:
    _close_progress(progress)
    _notify(__language__(33193), NOTIFY_WARNING)
    _log('manual download search failed for %s (%s)' % (language_code, exc), LOG_WARNING)
    return

  _close_progress(progress)
  if len(results) == 0:
    _notify(__language__(33177) % (language_label), NOTIFY_WARNING)
    return

  _notify_top_download_candidate(results)

  cache_token = str(uuid.uuid4())
  cache_payload = {
    'token': cache_token,
    'context': {
      'video_dir': video_dir,
      'video_basename': video_basename,
      'language_code': language_code,
      'language_label': language_label,
    },
    'results': [_serialize_download_result_for_cache(item) for item in results],
  }
  if not _save_download_results_cache(cache_payload):
    selected = _select_download_result_dialog_select(results, language_label)
    if selected is None or selected < 0 or selected >= len(results):
      return
    selected_result = results[selected]
    progress = xbmcgui.DialogProgress()
    try:
      progress.create(__scriptname__, __language__(33191))
      target_path = _write_download_payload_to_target(context, language_code, selected_result)
    except RuntimeError as exc:
      _close_progress(progress)
      _notify(_as_text(exc), NOTIFY_WARNING)
      return
    except Exception as exc:
      _close_progress(progress)
      _notify(__language__(33193), NOTIFY_WARNING)
      _log('manual download fallback write failed (%s)' % (exc), LOG_WARNING)
      return
    _close_progress(progress)
    _notify(__language__(33190) % (os.path.basename(target_path)), NOTIFY_INFO)
    _log('manual download fallback selected: language=%s path=%s provider=%s' % (language_code, target_path, selected_result.get('provider')), LOG_INFO)
    Download(target_path)
    return

  handle = int(sys.argv[1])
  for index, item in enumerate(results):
    url = 'plugin://%s/?action=downloadpick&token=%s&index=%d' % (__scriptid__, cache_token, index)
    listitem = _build_download_browser_listitem(item)
    xbmcplugin.addDirectoryItem(handle=handle, url=url, listitem=listitem, isFolder=False)

  try:
    xbmcplugin.setContent(handle, 'files')
  except Exception:
    pass

def _run_manual_download_action():
  if not _is_subtitle_download_enabled():
    _notify(__language__(33172), NOTIFY_WARNING)
    return

  video_dir, video_basename = _current_video_context()
  if not video_dir or not video_basename:
    _notify(__language__(33175), NOTIFY_WARNING)
    return

  language_code, language_label = _select_download_language()
  if not language_code:
    return

  downloaded_path = _run_download_for_language(video_dir, video_basename, language_code, language_label)
  if not downloaded_path:
    return
  Download(downloaded_path)

def _run_manual_download_pick_action():
  token = _as_text(params.get('token', '')).strip()
  index_raw = _as_text(params.get('index', '')).strip()
  if not token or not index_raw:
    _notify(__language__(33193), NOTIFY_WARNING)
    return

  try:
    result_index = int(index_raw)
  except Exception:
    _notify(__language__(33193), NOTIFY_WARNING)
    return

  cache_payload = _load_download_results_cache(token)
  if cache_payload is None:
    _notify(__language__(33193), NOTIFY_WARNING)
    return

  context = cache_payload.get('context') or {}
  results = cache_payload.get('results') or []
  if result_index < 0 or result_index >= len(results):
    _notify(__language__(33193), NOTIFY_WARNING)
    return

  selected_result = results[result_index]
  language_code = _canonicalize_language_code(context.get('language_code', '')) or _canonicalize_language_code(selected_result.get('language', ''))
  if not language_code:
    _notify(__language__(33194), NOTIFY_WARNING)
    return

  progress = xbmcgui.DialogProgress()
  try:
    progress.create(__scriptname__, __language__(33191))
    target_path = _write_download_payload_to_target(context, language_code, selected_result)
  except RuntimeError as exc:
    _close_progress(progress)
    _notify(_as_text(exc), NOTIFY_WARNING)
    return
  except Exception as exc:
    _close_progress(progress)
    _notify(__language__(33193), NOTIFY_WARNING)
    _log('manual download write failed (%s)' % (exc), LOG_WARNING)
    return

  _close_progress(progress)
  _notify(__language__(33190) % (os.path.basename(target_path)), NOTIFY_INFO)
  _log('manual download selected: language=%s path=%s provider=%s' % (language_code, target_path, selected_result.get('provider')), LOG_INFO)
  Download(target_path)

def _refresh_automatch_mode_from_slots(automatch):
  subtitle1 = automatch.get('subtitle1')
  subtitle2 = automatch.get('subtitle2')
  if subtitle1 and subtitle2 and subtitle1.lower() != subtitle2.lower():
    automatch['mode'] = 'full'
    automatch['missing'] = ''
    return automatch
  if subtitle1 and not subtitle2:
    automatch['mode'] = 'partial'
    automatch['missing'] = 'subtitle2'
    automatch['found_label'] = automatch.get('language1_label', '')
    automatch['missing_label'] = automatch.get('language2_label', '')
    return automatch
  if subtitle2 and not subtitle1:
    automatch['mode'] = 'partial'
    automatch['missing'] = 'subtitle1'
    automatch['found_label'] = automatch.get('language2_label', '')
    automatch['missing_label'] = automatch.get('language1_label', '')
    return automatch

  automatch['mode'] = 'none'
  automatch['missing'] = ''
  return automatch

def _attempt_auto_download_for_automatch(automatch, video_dir, video_basename):
  result = {
    'applied': False,
    'subtitle1': automatch.get('subtitle1'),
    'subtitle2': automatch.get('subtitle2'),
  }
  if not _is_subtitle_download_enabled():
    return result
  if not _is_download_auto_on_missing():
    return result
  if automatch.get('mode') not in ['partial', 'none']:
    return result
  if not video_dir or not video_basename:
    _notify(__language__(33175), NOTIFY_WARNING)
    return result

  targets = _build_translation_targets_for_automatch(automatch)
  if len(targets) == 0:
    return result

  selected = __msg_box__.select(__language__(33179), [__language__(33188), __language__(33189)])
  if selected != 1:
    _notify(__language__(33184), NOTIFY_INFO)
    return result

  for target in targets:
    downloaded_path = _run_download_for_language(video_dir, video_basename, target['code'], target['label'])
    if not downloaded_path:
      continue
    result['applied'] = True
    if target['slot'] == 'subtitle1':
      result['subtitle1'] = downloaded_path
    else:
      result['subtitle2'] = downloaded_path
    _notify(__language__(33183) % (target['label']), NOTIFY_INFO)

  if result['applied']:
    _notify(__language__(33195), NOTIFY_INFO)
  return result

def _match_subtitle_name(subtitle_name, video_basename, language_code, strict):
  name_lower = subtitle_name.lower()
  normalized_video_basename = _normalize_video_basename(video_basename)
  base_lower = normalized_video_basename.lower()

  if not name_lower.endswith('.srt'):
    return False

  name_without_ext = subtitle_name[:-4]
  normalized_name_without_ext = _normalize_video_basename(name_without_ext)
  if len(normalized_name_without_ext) <= len(normalized_video_basename):
    return False
  if not normalized_name_without_ext.lower().startswith(base_lower):
    return False

  tail = normalized_name_without_ext[len(normalized_video_basename):]
  if not tail:
    return False
  if tail[0] not in ['.', '-', '_']:
    return False

  tail_lower = tail.lower()
  return _language_tail_matches(tail_lower, language_code, strict)

def _find_subtitle_matches(video_dir, video_basename, language_code, strict):
  if not video_dir or not video_basename or not language_code:
    return []

  action_context = _get_action_video_context()
  files = action_context.list_directory_files(video_dir)
  check_russian = _canonicalize_language_code(language_code) == 'ru'

  matches = []
  seen = {}
  for subtitle_name in files:
    if _is_generated_subtitle_name(subtitle_name):
      continue
    if _match_subtitle_name(subtitle_name, video_basename, language_code, strict):
      full_path = os.path.join(video_dir, subtitle_name)
      lower_key = full_path.lower()
      if lower_key not in seen:
        seen[lower_key] = True
        if check_russian and _russian_subtitle_has_language_mismatch(
            action_context.read_subtitle_sample(full_path, 512 * 1024, binary=True)
        ):
          _log('local subtitle skipped: expected Russian dialogue in %s' % full_path, LOG_WARNING)
          continue
        matches.append(full_path)

  return matches

def _auto_match_subtitles(video_dir, video_basename, target_slots=None):
  result = {
      'mode': 'disabled',
      'subtitle1': None,
      'subtitle2': None,
      'found_label': '',
      'missing_label': '',
      'missing': '',
      'language1_label': _language_label('preferred_language_1'),
      'language2_label': _language_label('preferred_language_2'),
  }

  language1 = _parse_language_code('preferred_language_1')
  language2 = _parse_language_code('preferred_language_2')
  if target_slots is not None:
    strict = _get_match_strictness() == 'strict'
    result['matched_slots'] = {}
    for index, target_slot in enumerate(target_slots):
      language_code = _canonicalize_language_code(target_slot.get('code', ''))
      if not language_code:
        continue
      matches = _find_subtitle_matches(video_dir, video_basename, language_code, strict)
      if len(matches) != 1:
        continue
      result['matched_slots'][target_slot.get('slot', language_code)] = matches[0]
      if index == 0:
        result['subtitle1'] = matches[0]
      elif index == 1:
        result['subtitle2'] = matches[0]
    result['mode'] = 'full' if len(result['matched_slots']) == len(target_slots) else 'partial'
    _log('auto-match target slots: strict=%s matched=%d/%d' % (strict, len(result['matched_slots']), len(target_slots)), LOG_DEBUG)
    return result

  if not video_dir or not video_basename or not language1 or not language2 or language1 == language2:
    _log('auto-match disabled: video_dir=%s base=%s lang1=%s lang2=%s' % (video_dir, video_basename, language1, language2), LOG_DEBUG)
    return result

  strict = _get_match_strictness() == 'strict'
  matches1 = _find_subtitle_matches(video_dir, video_basename, language1, strict)
  matches2 = _find_subtitle_matches(video_dir, video_basename, language2, strict)
  _log('auto-match candidates: strict=%s lang1=%s count1=%d lang2=%s count2=%d' % (strict, language1, len(matches1), language2, len(matches2)), LOG_DEBUG)

  if len(matches1) == 1 and len(matches2) == 1 and matches1[0] != matches2[0]:
    result['mode'] = 'full'
    result['subtitle1'] = matches1[0]
    result['subtitle2'] = matches2[0]
    _log('auto-match full: %s | %s' % (result['subtitle1'], result['subtitle2']), LOG_INFO)
    return result

  if len(matches1) == 1 and len(matches2) == 0:
    result['mode'] = 'partial'
    result['subtitle1'] = matches1[0]
    result['found_label'] = _language_label('preferred_language_1')
    result['missing_label'] = _language_label('preferred_language_2')
    result['missing'] = 'subtitle2'
    _log('auto-match partial: found subtitle1=%s missing subtitle2' % (result['subtitle1']), LOG_INFO)
    return result

  if len(matches1) == 0 and len(matches2) == 1:
    result['mode'] = 'partial'
    result['subtitle2'] = matches2[0]
    result['found_label'] = _language_label('preferred_language_2')
    result['missing_label'] = _language_label('preferred_language_1')
    result['missing'] = 'subtitle1'
    _log('auto-match partial: found subtitle2=%s missing subtitle1' % (result['subtitle2']), LOG_INFO)
    return result

  if len(matches1) > 1 or len(matches2) > 1 or (len(matches1) == 1 and len(matches2) == 1 and matches1[0] == matches2[0]):
    result['mode'] = 'ambiguous'
    _log('auto-match ambiguous: count1=%d count2=%d' % (len(matches1), len(matches2)), LOG_WARNING)
    return result

  result['mode'] = 'none'
  _log('auto-match none: no usable subtitle match', LOG_INFO)
  return result

def _browse_for_subtitle(title, browse_dir):
  if not _is_usable_browse_dir(browse_dir):
    browse_dir = ''
  _, current_video_basename = _current_video_context()
  filter_season, filter_episode = _resolve_episode_filter(current_video_basename)

  show_prepicker = True
  while True:
    if show_prepicker and _is_usable_browse_dir(browse_dir):
      prepicker_entries = _build_subtitle_prepicker_entries(
        browse_dir,
        filter_season=filter_season,
        filter_episode=filter_episode
      )
      if len(prepicker_entries) > 0:
        options = []
        for label, _ in prepicker_entries:
          options.append(label)
        options.append(__language__(33132))
        options.append(__language__(33133))

        selected = __msg_box__.select(title, options)
        if selected is None or selected < 0 or selected == len(options) - 1:
          _log('subtitle pre-picker cancelled: %s' % (title), LOG_DEBUG)
          return None, browse_dir

        if selected < len(prepicker_entries):
          subtitle_path = prepicker_entries[selected][1]
          _log('subtitle selected from pre-picker: %s' % (subtitle_path), LOG_DEBUG)
          return subtitle_path, os.path.dirname(subtitle_path)

        show_prepicker = False

    subtitlefile = __msg_box__.browse(1, title, "video", ".zip|.srt", False, False, browse_dir, False)
    if subtitlefile is None or subtitlefile == '' or subtitlefile == browse_dir:
      return None, browse_dir

    selected_dir = os.path.dirname(subtitlefile)
    if subtitlefile.lower().endswith('.zip'):
      extracted_file = unzip(subtitlefile, [ ".srt" ])
      if extracted_file is None:
        browse_dir = selected_dir
        show_prepicker = True
        continue
      return extracted_file, selected_dir

    return subtitlefile, selected_dir

def _remember_last_used_dir(path):
  if not _is_usable_browse_dir(path):
    return

  try:
    __addon__.setSetting('last_used_subtitle_dir', path)
  except Exception:
    pass

def _prepare_and_merge_subtitles(subs, preserve_timing=False):
  substemp = []
  merged_temp = ''
  try:
    for sub in subs:
      sub = _complete_embedded_subtitle(sub)
      if not sub:
        raise RuntimeError('Embedded subtitle extraction was cancelled or failed.')
      # Python can fail to read subtitles from special Kodi locations (for example smb://).
      # Copy each selected subtitle to a local temporary file first.
      subtemp = os.path.join(__temp__, "%s" % (str(uuid.uuid4())))
      if not xbmcvfs.copy(sub, subtemp):
        raise RuntimeError(__language__(33043))
      substemp.append(subtemp)
    merged_temp = mergesubs(substemp, preserve_timing=preserve_timing)

    if len(subs) > 1:
      primary = subs[0]
      if os.path.dirname(primary) == os.path.join(__profile__, 'embedded_references'):
        primary = subs[1]
      merged_output = _build_merged_ass_output_path(primary)
    else:
      merged_output = _build_single_ass_output_path(subs[0])
    if xbmcvfs.exists(merged_output):
      xbmcvfs.delete(merged_output)

    if xbmcvfs.copy(merged_temp, merged_output):
      _set_writable_permissions(merged_output, is_directory=False)
      xbmcvfs.delete(merged_temp)
      _log('merged subtitles: count=%d output=%s' % (len(subs), merged_output), LOG_INFO)
      return merged_output

    _log('merged subtitles copy to DualSubtitles failed, using temp output=%s' % (merged_temp), LOG_WARNING)
    return merged_temp
  finally:
    for subtemp in substemp:
      xbmcvfs.delete(subtemp)

def _enforce_dual_bottom_stack_visibility(ass_path):
  """Ensure dual ASS subtitles are visible together near the bottom.

  Some skins/overlays make top-aligned lines hard to see. For dual output we
  force top-style to bottom alignment with a higher vertical margin so both
  languages remain visible at once.
  """
  path = _as_text(ass_path).strip()
  if not path or not path.lower().endswith('.ass'):
    return
  if not xbmcvfs.exists(path):
    return

  try:
    with open(path, 'rb') as handle:
      raw = handle.read()
  except Exception as exc:
    _log('dual ass visibility patch read failed (%s): %s' % (path, exc), LOG_WARNING)
    return

  text = _as_text(raw)
  lines = text.splitlines()
  changed = False
  patched = []

  for line in lines:
    if line.startswith('Style: top-style,'):
      prefix, body = line.split(': ', 1)
      fields = body.split(',')
      if len(fields) >= 23:
        fields[18] = '2'  # Alignment -> bottom-center
        try:
          margin_v = int(_as_text(fields[21]).strip() or '0')
        except Exception:
          margin_v = 0
        if margin_v < 56:
          fields[21] = '56'
        line = '%s: %s' % (prefix, ','.join(fields))
        changed = True
    patched.append(line)

  if not changed:
    return

  try:
    with open(path, 'wb') as handle:
      handle.write(_to_utf8_bytes('\n'.join(patched) + '\n'))
    _log('dual ass visibility patch applied: %s' % (path), LOG_INFO)
  except Exception as exc:
    _log('dual ass visibility patch write failed (%s): %s' % (path, exc), LOG_WARNING)

def _pick_subtitles_with_settings(start_dir, apply_no_match_behavior=False, force_manual_both=False):
  second_required = _is_second_subtitle_required()
  behavior = 'manual_both'
  if apply_no_match_behavior:
    behavior = _get_no_match_behavior()
  if force_manual_both:
    behavior = 'manual_both'

  if behavior == 'stop':
    _log('no-match behavior=stop; aborting manual picker', LOG_INFO)
    _notify(__language__(33039), NOTIFY_WARNING)
    return None, None, ''

  _log('manual picker behavior=%s second_required=%s start_dir=%s' % (behavior, second_required, start_dir), LOG_DEBUG)
  subtitle1, subtitle1_dir = _browse_for_subtitle(__language__(33005), start_dir)
  if subtitle1 is None:
    _log('manual picker cancelled on first subtitle', LOG_DEBUG)
    return None, None, ''

  if behavior == 'first_only' and not second_required:
    _log('manual picker using first subtitle only: %s' % (subtitle1), LOG_INFO)
    return subtitle1, None, subtitle1_dir

  title2 = __language__(33006) + ' ' + __language__(33009)
  subtitle2, _ = _browse_for_subtitle(title2, subtitle1_dir)
  if subtitle2 is None and second_required:
    _log('manual picker cancelled second subtitle while required', LOG_WARNING)
    _notify(__language__(33040), NOTIFY_WARNING)
    return None, None, ''

  _log('manual picker selected subtitle1=%s subtitle2=%s' % (subtitle1, subtitle2), LOG_INFO)
  return subtitle1, subtitle2, subtitle1_dir

def _finalize_selected_subtitle_paths(
  subtitle1,
  subtitle2,
  subtitle1_dir='',
  smart_sync_temp_files=None,
  show_notifications=True,
  register_download_item=True,
  preserve_timing=False
):
  if subtitle1 is None:
    return False

  if smart_sync_temp_files is None:
    smart_sync_temp_files = []

  if not subtitle1_dir:
    subtitle1_dir = os.path.dirname(subtitle1)
  _remember_last_used_dir(subtitle1_dir)
  _log('selected subtitles before merge: subtitle1=%s subtitle2=%s' % (subtitle1, subtitle2), LOG_INFO)

  subs = [subtitle1]
  if subtitle2 is not None:
    subs.append(subtitle2)

  try:
    finalfile = _prepare_and_merge_subtitles(subs, preserve_timing=preserve_timing)
  except Exception as exc:
    _log('subtitle merge failed: %s' % (exc), LOG_ERROR)
    if show_notifications:
      _notify(__language__(33042), NOTIFY_ERROR)
    __msg_box__.ok(__language__(32531), str(exc))
    return False
  finally:
    for temp_sync_path in smart_sync_temp_files:
      try:
        if temp_sync_path and temp_sync_path.startswith(__temp__):
          xbmcvfs.delete(temp_sync_path)
      except Exception:
        pass

  if len(subs) > 1:
    _enforce_dual_bottom_stack_visibility(finalfile)
  if not _activate_subtitle_for_playback(finalfile, register_download_item):
    return False
  if show_notifications:
    if len(subs) > 1:
      _notify(__language__(33041), NOTIFY_INFO)
    else:
      _notify(__language__(33045), NOTIFY_INFO)
  return True

def _build_lucky_target_slots():
  language1 = _parse_language_code('preferred_language_1')
  language2 = _parse_language_code('preferred_language_2')
  if not language1 or not language2 or language1 == language2:
    return []

  return [
    {
      'slot': 'subtitle1',
      'code': language1,
      'label': _language_label('preferred_language_1'),
      'path': '',
      'origin': 'missing',
    },
    {
      'slot': 'subtitle2',
      'code': language2,
      'label': _language_label('preferred_language_2'),
      'path': '',
      'origin': 'missing',
    }
  ]

def _build_lucky_single_target_slot():
  target_code = _parse_language_code('lucky_single_language')
  if not target_code:
    target_code = _parse_language_code('preferred_language_1')
  if not target_code:
    return {}

  target_label = _language_display_name(target_code)
  if not target_label:
    target_label = target_code.upper()

  return {
    'slot': 'subtitle1',
    'code': target_code,
    'label': target_label,
    'path': '',
    'origin': 'missing',
  }

def _lucky_missing_slots(slots):
  missing = []
  for slot in slots:
    if not slot.get('path'):
      missing.append(slot)
  return missing

def _pick_lucky_translation_source(video_dir, video_basename, english_reference_path, slots, exclude_source_paths=None, english_only=False):
  excluded = set()
  for item in exclude_source_paths or []:
    value = _as_text(item).strip()
    if value:
      excluded.add(os.path.normcase(os.path.normpath(value)))

  def _is_excluded(path):
    value = _as_text(path).strip()
    if not value:
      return False
    try:
      normalized = os.path.normcase(os.path.normpath(value))
    except Exception:
      normalized = value.lower()
    return normalized in excluded

  if english_reference_path and xbmcvfs.exists(english_reference_path) and not _is_excluded(english_reference_path):
    return english_reference_path

  local_english_exact = _pick_best_exact_local_language_match(video_dir, video_basename, 'en')
  if local_english_exact and not _is_excluded(local_english_exact):
    return local_english_exact

  local_english_likely = _pick_best_local_likely_language_match(video_dir, video_basename, 'en')
  if local_english_likely and not _is_excluded(local_english_likely):
    return local_english_likely

  if english_only:
    for slot in slots or []:
      slot_path = _as_text(slot.get('path', '')).strip()
      if not slot_path or _is_excluded(slot_path):
        continue
      detected_code = _guess_language_code_from_path(slot_path)
      if detected_code == 'en':
        return slot_path
    return ''

  for slot in slots:
    slot_path = slot.get('path')
    if slot_path and not _is_excluded(slot_path):
      return slot_path

  local_files = _list_srt_files(video_dir, include_generated=False)
  for item in local_files:
    if not _is_excluded(item):
      return item
  return ''

def _create_lucky_progress():
  progress = None
  try:
    progress = xbmcgui.DialogProgress()
    progress.create(__language__(33230), __language__(33236))
  except Exception:
    progress = None
  return progress

def _update_lucky_progress(progress, percent, line1='', line2=''):
  _progress_update(progress, percent, line1, line2)
  if progress is None:
    return True
  try:
    if progress.iscanceled():
      return False
  except Exception:
    pass
  return True

def _show_lucky_center_summary(title, lines):
  cleaned = []
  for line in lines or []:
    text = _as_text(line).strip()
    if text:
      if len(text) > 120:
        text = '%s...' % (text[:117])
      cleaned.append(text)
  if len(cleaned) > 8:
    cleaned = [cleaned[0]] + cleaned[-7:]
  if len(cleaned) == 0:
    return
  summary_text = '[CR]'.join(cleaned)
  try:
    player = xbmc.Player()
    if player.isPlayingVideo():
      # Avoid modal dialogs during playback; they can feel like flow aborts.
      _notify(summary_text, NOTIFY_INFO, timeout=5500)
      return
  except Exception:
    pass
  try:
    __msg_box__.ok(_as_text(title) or __language__(33230), summary_text)
  except Exception:
    pass

def _lucky_slot_label(slot):
  label = _as_text((slot or {}).get('label', (slot or {}).get('code', 'Target'))).strip()
  if label:
    return label
  return 'Target'

def _notify_lucky_missing_language_subtitles(language_label):
  label = _as_text(language_label).strip() or 'requested'
  _notify("Couldn't find any %s subtitles." % (label), NOTIFY_INFO, timeout=5500)

def _build_lucky_single_result_summary(slot, english_preview_tested=False, english_preview_in_sync=False, smartsync_applied=False, overall_success=True):
  return _build_lucky_dual_result_summary([slot], english_preview_tested, english_preview_in_sync, smartsync_applied, overall_success)

def _build_lucky_dual_result_summary(slots, english_preview_tested=False, english_preview_in_sync=False, smartsync_applied=False, overall_success=True):
  slots = slots or []
  missing = [_lucky_slot_label(slot) for slot in slots if not slot.get('path')]
  uncertain = [_lucky_slot_label(slot) for slot in slots if slot.get('path') and slot.get('timing') in ('unverified', 'wrong_language')]
  if overall_success and not missing:
    line = ' + '.join(_lucky_slot_label(slot) for slot in slots) + ' subtitles ready.'
    if uncertain:
      return [line, 'Timing not verified: %s.' % ', '.join(uncertain)]
    return [line]
  if missing:
    return ['Could not prepare: %s.' % ', '.join(missing), 'Search again or choose another subtitle.']
  return ['Could not finish loading subtitles.', 'Try again or choose another subtitle.']


def _pause_lucky_background_playback():
  player = xbmc.Player()
  try:
    if not player.isPlayingVideo():
      return False
  except Exception:
    return False

  try:
    if xbmc.getCondVisibility('Player.Paused'):
      return False
  except Exception:
    pass

  try:
    player.pause()
    xbmc.sleep(180)
    _log('lucky: playback paused for background processing', LOG_INFO)
    return True
  except Exception as exc:
    _log('lucky: failed to pause playback for background processing (%s)' % (exc), LOG_WARNING)
    return False

def _pause_playback_for_lucky_step():
  state = {
    'can_resume': False,
    'was_playing_video': False,
    'was_paused': False,
  }

  player = xbmc.Player()
  try:
    state['was_playing_video'] = bool(player.isPlayingVideo())
  except Exception:
    return state

  if not state['was_playing_video']:
    return state

  try:
    state['was_paused'] = bool(xbmc.getCondVisibility('Player.Paused'))
  except Exception:
    state['was_paused'] = False

  if state['was_paused']:
    return state

  try:
    player.pause()
    xbmc.sleep(180)
    state['can_resume'] = True
    _log('lucky translation: playback paused for AI translation step', LOG_INFO)
  except Exception as exc:
    _log('lucky translation: failed to pause playback (%s)' % (exc), LOG_WARNING)

  return state

def _resume_playback_for_lucky_step(state):
  if not state or not state.get('can_resume'):
    return

  player = xbmc.Player()
  try:
    if not player.isPlayingVideo():
      return
  except Exception:
    return

  try:
    is_paused_now = bool(xbmc.getCondVisibility('Player.Paused'))
  except Exception:
    is_paused_now = False

  if not is_paused_now:
    return

  try:
    player.pause()
    xbmc.sleep(180)
    _log('lucky translation: playback resumed after AI translation step', LOG_INFO)
  except Exception as exc:
    _log('lucky translation: failed to resume playback (%s)' % (exc), LOG_WARNING)

def _normalize_subtitle_preview_text(text):
  normalized = _as_text(text)
  normalized = normalized.replace('\\N', ' ')
  normalized = normalized.replace('\n', ' ')
  normalized = re.sub(r'\{\\[^}]*\}', ' ', normalized)
  normalized = re.sub(r'<[^>]+>', ' ', normalized)
  normalized = re.sub(r'\[[^\]]+\]', ' ', normalized)
  normalized = re.sub(r'\s+', ' ', normalized).strip()
  return normalized

def _is_non_dialogue_cue(text):
  return (
    not re.search(r'[^\W_]', text)
    or bool(re.fullmatch(r'(?:\([^()]+\)\s*)+', text))
    or bool(re.match(
      r'^(?:[-–—]\s*)?(?:https?://|www\.|(?:addic7ed|opensubtitles)\.(?:com|org)\b'
      r'|(?:subtitles?|sync(?:ed|hronized)?|translated|corrected|captions?)\s+by\b'
      r'|sync\s*(?:&(?:amp;)?|and)\s*corrections\b|advertise\b.*\bhere\b'
      r'|become\s+a\s+vip\s+member\b)',
      text, re.IGNORECASE
    ))
  )

def _subtitle_preview_start_ms(subtitle_path):
  local_copy = ''
  dialogue_starts = []
  try:
    subtitle_data, local_copy = _load_subtitle_for_processing(subtitle_path)
    for event in getattr(subtitle_data, 'events', []):
      if getattr(event, 'is_comment', False):
        continue
      text = _normalize_subtitle_preview_text(getattr(event, 'text', ''))
      if _is_non_dialogue_cue(text):
        continue
      start = max(0, int(event.start))
      if start in dialogue_starts:
        continue
      dialogue_starts.append(start)
      if len(dialogue_starts) == 3:
        break
  except Exception as exc:
    _log('lucky english preview parse failed: %s' % (exc), LOG_WARNING)
  finally:
    try:
      if local_copy and xbmcvfs.exists(local_copy):
        xbmcvfs.delete(local_copy)
    except Exception:
      pass
  return dialogue_starts[-1] if dialogue_starts else 0

def _capture_lucky_preview_state():
  state = {
    'valid': False,
    'play_time_seconds': 0.0,
    'subtitle_path': '',
    'subtitle_index': None,
    'subtitle_visible': None,
    'paused': None,
    'was_fullscreen_video': False,
  }

  player = xbmc.Player()
  try:
    if not player.isPlayingVideo():
      return state
  except Exception:
    return state

  try:
    state['play_time_seconds'] = float(max(0.0, player.getTime()))
  except Exception:
    state['play_time_seconds'] = 0.0

  try:
    subtitle_path = _as_text(xbmc.getInfoLabel('VideoPlayer.SubtitlesFilename')).strip()
    if not subtitle_path:
      subtitle_path = _as_text(xbmc.getInfoLabel('VideoPlayer.SubtitlesFile')).strip()
    state['subtitle_path'] = subtitle_path
  except Exception:
    state['subtitle_path'] = ''

  try:
    state['subtitle_visible'] = bool(xbmc.getCondVisibility('VideoPlayer.SubtitlesEnabled'))
  except Exception:
    state['subtitle_visible'] = None
  try:
    state['paused'] = bool(xbmc.getCondVisibility('Player.Paused'))
    request = {'jsonrpc': '2.0', 'id': 1, 'method': 'Player.GetProperties',
               'params': {'playerid': 1, 'properties': ['currentsubtitle']}}
    selected = json.loads(xbmc.executeJSONRPC(json.dumps(request)))['result']['currentsubtitle']
    if selected and selected['index'] >= 0:
      state['subtitle_index'] = selected['index']
  except Exception:
    pass

  try:
    state['was_fullscreen_video'] = bool(xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)'))
  except Exception:
    state['was_fullscreen_video'] = False

  state['valid'] = True
  return state

def _restore_lucky_preview_state(state):
  if not state or not state.get('valid'):
    return

  player = xbmc.Player()
  try:
    if not player.isPlayingVideo():
      return
  except Exception:
    return

  play_time = state.get('play_time_seconds')
  try:
    play_time = float(play_time)
  except Exception:
    play_time = None

  if play_time is not None and play_time >= 0.0:
    try:
      player.seekTime(play_time)
    except Exception as exc:
      _log('lucky english preview restore seek failed: %s' % (exc), LOG_WARNING)

  subtitle_path = _as_text(state.get('subtitle_path', '')).strip()
  try:
    if state.get('subtitle_index') is not None:
      player.setSubtitleStream(state['subtitle_index'])
    elif subtitle_path and xbmcvfs.exists(subtitle_path):
      player.setSubtitles(subtitle_path)
  except Exception as exc:
    _log('lucky preview restore subtitles failed: %s' % (exc), LOG_WARNING)

  try:
    if state.get('paused') is not None and bool(xbmc.getCondVisibility('Player.Paused')) != state['paused']:
      player.pause()
  except Exception:
    pass

  subtitle_visible = state.get('subtitle_visible')
  if subtitle_visible is not None:
    try:
      player.showSubtitles(bool(subtitle_visible))
    except Exception as exc:
      _log('lucky english preview restore visibility failed: %s' % (exc), LOG_WARNING)

  expected_fullscreen = bool(state.get('was_fullscreen_video'))
  try:
    current_fullscreen = bool(xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)'))
  except Exception:
    current_fullscreen = expected_fullscreen

  if expected_fullscreen != current_fullscreen:
    try:
      xbmc.executebuiltin('Action(FullScreen)')
      xbmc.sleep(120)
    except Exception as exc:
      _log('lucky english preview restore fullscreen state failed: %s' % (exc), LOG_WARNING)

def _run_lucky_english_sync_preview(english_reference_path, start_ms=None):
  result = {
    'started': False,
    'state': {},
  }
  if not english_reference_path:
    return result

  player = xbmc.Player()
  try:
    if not player.isPlayingVideo():
      return result
  except Exception:
    return result

  result['state'] = _capture_lucky_preview_state()

  preview_start_ms = _subtitle_preview_start_ms(english_reference_path) if start_ms is None else start_ms
  if start_ms is not None:
    try:
      if preview_start_ms >= player.getTotalTime() * 1000:
        return result
    except RuntimeError:
      return result
  seek_seconds = max(0.0, (float(preview_start_ms) / 1000.0) - 1.0)

  try:
    player.setSubtitles(english_reference_path)
  except Exception as exc:
    _log('lucky preview setSubtitles failed: %s' % (exc), LOG_WARNING)
    return result

  try:
    player.showSubtitles(True)
  except Exception:
    pass

  try:
    player.seekTime(seek_seconds)
    if result['state'].get('paused'):
      player.pause()
  except Exception as exc:
    _log('lucky preview seek failed: %s' % (exc), LOG_WARNING)
    _restore_lucky_preview_state(result['state'])
    return result

  result['started'] = True
  return result

def _focus_video_for_lucky_preview(state=None):
  # Ensure preview is visible on top of subtitle/search dialogs.
  try:
    xbmc.executebuiltin('Dialog.Close(subtitlesearch,true)')
  except Exception:
    pass
  try:
    xbmc.executebuiltin('Dialog.Close(DialogSubtitles.xml,true)')
  except Exception:
    pass
  try:
    xbmc.executebuiltin('Dialog.Close(subtitlesettings,true)')
  except Exception:
    pass
  try:
    xbmc.executebuiltin('Dialog.Close(videoosd,true)')
  except Exception:
    pass
  try:
    xbmc.executebuiltin('Dialog.Close(DialogSettings.xml,true)')
  except Exception:
    pass
  try:
    if not xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)'):
      xbmc.executebuiltin('Action(FullScreen)')
      xbmc.sleep(120)
  except Exception:
    pass

def _let_lucky_preview_play(duration_ms=5000):
  # Let users actually watch subtitle timing in fullscreen before asking.
  _notify(
    'Check the English reference against the spoken dialogue. A timing question follows after 5 seconds.',
    NOTIFY_INFO,
    timeout=4500
  )
  # Close subtitle dialogs again in case the skin re-opened one.
  _focus_video_for_lucky_preview()
  try:
    xbmc.sleep(max(0, int(duration_ms)))
  except Exception:
    pass

def _show_lucky_english_preview_dialog(english_reference_path):
  # Use a select dialog with 3 explicit options so the UI is identical on
  # every platform (Windows, CoreELEC, LibreELEC, etc.).  The old yesno
  # fallback rendered differently per skin/platform.
  _PREVIEW_OPTIONS = [
    __language__(33271),  # "In Sync"
    __language__(33273),  # "Not In Sync"
    __language__(33133),  # "Cancel"
  ]
  _PREVIEW_MAP = {0: 'sync', 1: 'not_sync', 2: 'cancel'}

  if LuckyPreviewDialog is not None:
    subtitle_name = os.path.basename(_as_text(english_reference_path).strip())
    if not subtitle_name:
      subtitle_name = _as_text(english_reference_path).strip()
    try:
      dialog = LuckyPreviewDialog(
        LUCKY_PREVIEW_XML,
        __cwd__,
        'default',
        '1080i',
        heading=__language__(33230),
        subtitle=subtitle_name,
        message=__language__(33272),
        sync_label=__language__(33271),
        not_sync_label=__language__(33273),
        cancel_label=__language__(33133)
      )
      dialog.doModal()
      selection = _as_text(getattr(dialog, 'result', '')).lower().strip()
      del dialog
      if selection in ('sync', 'not_sync', 'cancel'):
        return selection
    except Exception as exc:
      _log('lucky preview dialog failed (%s), using select fallback' % (exc), LOG_WARNING)

  # Consistent 3-option select dialog — looks identical on all platforms.
  try:
    chosen = __msg_box__.select(__language__(33269), _PREVIEW_OPTIONS)
    return _PREVIEW_MAP.get(chosen, 'cancel')
  except Exception:
    return 'cancel'

def _run_lucky_translate_missing_slots(
  slots,
  video_dir,
  video_basename,
  english_reference_path,
  exclude_source_paths=None,
  require_english_source=False,
  notify=False,
  progress_callback=None,
  user_requested=False
):
  if not user_requested:
    _log('lucky translation skipped: no explicit AI action selected', LOG_INFO)
    return
  missing_slots = _lucky_missing_slots(slots)
  if len(missing_slots) == 0:
    return
  if not _is_lucky_ai_translate_enabled():
    return

  if not _is_ai_translation_enabled() or not _get_openai_api_key():
    for slot in missing_slots:
      if notify:
        _notify(__language__(33247) % (slot['label']), NOTIFY_WARNING, timeout=4500)
    return

  playback_state = _pause_playback_for_lucky_step()

  source_subtitle = _pick_lucky_translation_source(
    video_dir,
    video_basename,
    english_reference_path,
    slots,
    exclude_source_paths=exclude_source_paths,
    english_only=require_english_source
  )
  if not source_subtitle:
    if require_english_source:
      _log('lucky translation skipped: no English source available for missing targets', LOG_WARNING)
    for slot in missing_slots:
      if notify:
        _notify(__language__(33247) % (slot['label']), NOTIFY_WARNING, timeout=4500)
    _resume_playback_for_lucky_step(playback_state)
    return

  source_language_code = _guess_language_code_from_path(source_subtitle)
  source_label = _language_display_name(source_language_code)
  if not source_label or source_language_code == 'auto':
    source_label = os.path.basename(source_subtitle)

  # Always require explicit user confirmation before AI translation in Lucky flow.
  target_labels = []
  for slot in missing_slots:
    label = _as_text(slot.get('label', slot.get('code', 'target'))).strip()
    if label:
      target_labels.append(label)
  target_text = ', '.join(target_labels) if len(target_labels) > 0 else 'target subtitles'
  prompt = 'Translate with AI from %s to %s?' % (source_label, target_text)
  prompt += '[CR][CR]This sends subtitle text to OpenAI.'
  try:
    confirmed = __msg_box__.select(
      prompt, [__language__(33133), 'Translate with AI']
    ) == 1
  except Exception:
    confirmed = False
  if not confirmed:
    _log('lucky translation skipped: user did not confirm AI translation (%s -> %s)' % (source_label, target_text), LOG_INFO)
    _resume_playback_for_lucky_step(playback_state)
    return

  try:
    for slot in missing_slots:
      target_label = _as_text(slot.get('label', slot.get('code', 'target')))
      if progress_callback is not None:
        try:
          progress_callback(__language__(33304) % (source_label, target_label))
        except Exception:
          pass
      _log(
        'lucky translation step: translating %s -> %s using AI (source=%s)'
        % (source_label, target_label, source_subtitle),
        LOG_INFO
      )
      try:
        translated_path = _translate_subtitle_file(source_subtitle, source_language_code, slot['code'])
        slot['path'] = translated_path
        slot['source_path'] = translated_path
        slot['timing'] = 'aligned' if source_subtitle == english_reference_path else 'unverified'
        slot['origin'] = 'translated'
        if notify:
          _notify(__language__(33243) % (slot['label'], source_label), NOTIFY_INFO, timeout=3500)
        _log('lucky translation created for %s from %s: %s' % (slot['code'], source_subtitle, translated_path), LOG_INFO)
      except JobCancelled:
        break
      except Exception as exc:
        _log('lucky translation failed for %s (%s)' % (slot['code'], exc), LOG_WARNING)
        if notify:
          _notify(__language__(33247) % (slot['label']), NOTIFY_WARNING, timeout=4500)
  finally:
    _resume_playback_for_lucky_step(playback_state)

def _cleanup_lucky_temp_sync_files(temp_paths):
  for temp_sync_path in temp_paths or []:
    try:
      if temp_sync_path and temp_sync_path.startswith(__temp__):
        xbmcvfs.delete(temp_sync_path)
    except Exception:
      pass

def _recover_lucky_subtitles(slots, video_dir, video_basename, reference_path, temp_paths):
  """Let the viewer choose how to handle a missing or unverified language."""
  global ACTIVE_LUCKY_REQUEST
  for slot in _lucky_missing_slots(slots):
    while not slot.get('path'):
      available = [item for item in slots if item.get('path')]
      actions = ['cancel', 'download']
      options = [__language__(33133), 'Find another %s subtitle' % slot['label']]
      if reference_path and slot.get('unsynced_path'):
        actions.append('sync')
        options.append('Fix %s timing manually using English' % slot['label'])
      if available:
        actions.append('single')
        options.append('Watch with %s only' % available[0]['label'])
        if reference_path and available[0]['code'] != 'en':
          actions.append('pair')
          options.append('Watch with %s and English' % available[0]['label'])
      if reference_path and _is_lucky_ai_translate_enabled() and _is_ai_translation_enabled() and _get_openai_api_key():
        actions.append('translate')
        options.append('Translate English to %s with AI...' % slot['label'])
      message = ('Could not match %s timing to English.' if slot.get('rejected_candidates') or
                 slot.get('unsynced_path') else 'No usable %s subtitle found.') % slot['label']
      selected = __msg_box__.select(message, options)
      if selected is None or selected < 0 or selected >= len(actions) or actions[selected] == 'cancel':
        return False
      action = actions[selected]
      _log('lucky recovery selected: language=%s action=%s' % (slot['code'], action), LOG_INFO)
      if action in ('single', 'pair'):
        track = available[0]
        previous_request = ACTIVE_LUCKY_REQUEST
        chosen = [track] if action == 'single' else [track, {'code': 'en'}]
        ACTIVE_LUCKY_REQUEST = _lucky_playback_key(chosen)
        try:
          if action == 'single':
            loaded = _finalize_lucky_single_display(track['path'], video_dir, [])
          else:
            loaded = _finalize_lucky_dual_display(track['path'], reference_path, video_dir, [], preserve_timing=True)
        finally:
          ACTIVE_LUCKY_REQUEST = previous_request
        if loaded:
          if action == 'single' and track['path'] in temp_paths:
            temp_paths.remove(track['path'])
          _notify('Showing %s subtitles.' % (track['label'] if action == 'single' else track['label'] + ' and English'))
          return False
        _notify('Kodi could not load the selected subtitles.', NOTIFY_WARNING)
        continue
      if action == 'translate':
        _run_lucky_translate_missing_slots(
          [slot], video_dir, video_basename, reference_path,
          require_english_source=True, user_requested=True
        )
        continue
      target = slot.get('unsynced_path') if action == 'sync' else _run_download_for_language(
        video_dir, video_basename, slot['code'], slot['label'], excluded_candidates=slot.get('rejected_candidates', ())
      )
      if not target:
        continue
      slot['unsynced_path'] = target
      if reference_path and action == 'download':
        result = _run_lucky_smartsync_to_reference(reference_path, target)
        if result.get('timing') not in ('aligned', 'synced'):
          if result.get('timing') == 'wrong_language':
            slot['unsynced_path'] = ''
          _notify('This download did not match the English reference.', NOTIFY_WARNING)
          continue
        slot['path'] = result.get('path') or target
        slot['timing'] = result['timing']
        temp_paths.extend(result.get('temp_paths', []))
      elif reference_path:
        result = _run_smart_sync_pipeline(
          reference_path, target, allow_ai_fallback=False,
          video_dir=video_dir, video_basename=video_basename
        )
        if result.get('cancelled') or not result.get('applied'):
          continue
        slot['path'] = result.get('play_path') or target
        slot['timing'] = 'confirmed'
        temp_paths.extend(result.get('temp_paths', []))
      else:
        slot['path'] = target
        slot['timing'] = 'unverified'
      slot['source_path'] = target
  return True

def _finalize_lucky_single_display(subtitle_path, video_dir, smart_sync_temp_files):
  """Activate one acquired subtitle; kept separate from dual presentation."""
  if not subtitle_path:
    return False
  subtitle_path = _complete_embedded_subtitle(subtitle_path)
  if not subtitle_path:
    return False
  _remember_last_used_dir(os.path.dirname(subtitle_path) or video_dir)
  # A playback-only SmartSync target may itself be a temporary file. Keep it
  # alive for Kodi instead of deleting it as the dual merge path does.
  return _activate_subtitle_for_playback(subtitle_path)

def _finalize_lucky_dual_display(subtitle1, subtitle2, video_dir, smart_sync_temp_files, preserve_timing=False):
  """Merge and activate two acquired subtitles."""
  subtitle_dir = os.path.dirname(subtitle1) if subtitle1 else video_dir
  return _finalize_selected_subtitle_paths(
    subtitle1,
    subtitle2,
    subtitle1_dir=subtitle_dir,
    smart_sync_temp_files=smart_sync_temp_files,
    show_notifications=False,
    register_download_item=True,
    preserve_timing=preserve_timing
  )

def _lucky_cache_file(slots):
  key = [_current_video_file_path(), [slot['code'] for slot in slots]]
  return os.path.join(__profile__, 'lucky', hashlib.sha256(json.dumps(key).encode()).hexdigest() + '.json')


def _lucky_cache_signature(reference_path, sources, outputs):
  video = _current_video_file_path()
  media_hash, size = _compute_file_hash_and_size(video)
  if not media_hash or not all([reference_path] + sources + outputs):
    return None
  try:
    files = {}
    for path in dict.fromkeys([reference_path] + sources + outputs):
      stat = xbmcvfs.Stat(path)
      if not 0 < stat.st_size() <= 5 * 1024 * 1024:
        return None
      handle = xbmcvfs.File(path)
      try:
        data = bytes(handle.readBytes(stat.st_size()))
      finally:
        handle.close()
      if len(data) != stat.st_size():
        return None
      files[path] = hashlib.sha256(data).hexdigest()
    return [2, video, media_hash, size, xbmcvfs.Stat(video).st_mtime(),
            _is_smart_sync_frame_rate_correction_enabled(), files]
  except Exception:
    return None


def _load_lucky_timing_cache(slots, reference_path):
  try:
    with open(_lucky_cache_file(slots), encoding='utf-8') as handle:
      saved = json.load(handle)
    sources = [slot.get('path') for slot in slots]
    outputs = saved['outputs']
    if (saved['reference'] == reference_path and saved['sources'] == sources and
        len(outputs) == len(sources) and saved['signature'] and
        saved['signature'] == _lucky_cache_signature(reference_path, sources, outputs)):
      return outputs
  except (OSError, ValueError, KeyError, TypeError):
    pass
  return None


def _save_lucky_timing_cache(slots, reference_path):
  sources = [slot.get('source_path') or slot['path'] for slot in slots]
  outputs = [slot['path'] for slot in slots]
  if any(slot.get('timing') not in ('aligned', 'synced', 'confirmed') for slot in slots):
    return
  if any(_is_generated_subtitle_name(path) and not path.lower().endswith('.smartsync.srt') for path in outputs):
    return
  signature = _lucky_cache_signature(reference_path, sources, outputs)
  if signature is None:
    return
  path = _lucky_cache_file(slots)
  temp_path = '%s.%s.tmp' % (path, uuid.uuid4())
  try:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(temp_path, 'w', encoding='utf-8') as handle:
      json.dump({'sources': sources, 'outputs': outputs, 'reference': reference_path, 'signature': signature}, handle)
    os.replace(temp_path, path)
  except OSError as exc:
    _log('lucky timing cache write failed: %s' % exc, LOG_WARNING)
  finally:
    if os.path.exists(temp_path):
      os.remove(temp_path)


def _lucky_playback_key(slots):
  codes = [slot['code'] for slot in slots]
  if len(codes) == 2:
    settings = ['subtitle_locations', 'dualsub_swap', 'autoShft', 'autoShftAmt', 'minTime']
    settings.extend(prefix + field for prefix in ('top_', 'bottom_') for field in (
      'fontsize', 'bold', 'font', 'color', 'background', 'shadow', 'outline', 'verticalmargin'))
    codes.append(hashlib.sha256(json.dumps([__addon__.getSetting(k) for k in settings]).encode()).hexdigest())
  return codes


def _legacy_lucky_outputs(slots):
  # Older versions kept verified track hashes, but did not store the playback choice.
  try:
    with open(_lucky_cache_file(slots), encoding='utf-8') as handle:
      saved = json.load(handle)
    outputs = saved['outputs']
    signature = saved['signature']
    if (len(outputs) == len(slots) and signature and
        signature == _lucky_cache_signature(saved['reference'], saved['sources'], outputs)):
      return outputs
  except (OSError, ValueError, KeyError, TypeError):
    pass
  return None


def _run_lucky_acquisition(slots):
  global ACTIVE_LUCKY_REQUEST
  video = _current_video_file_path()
  try:
    if video and len(slots) in (1, 2):
      ACTIVE_LUCKY_REQUEST = _lucky_playback_key(slots)
      saved = playback_choice.lookup(__profile__, video, ACTIVE_LUCKY_REQUEST)
      if saved and _activate_subtitle_for_playback(saved):
        _log('i feel lucky: reused saved playback subtitles', LOG_INFO)
        _notify('Using your saved subtitles.')
        return
      outputs = _legacy_lucky_outputs(slots)
      if outputs:
        video_dir, _ = _current_video_context()
        loaded = (_finalize_lucky_single_display(outputs[0], video_dir, []) if len(outputs) == 1 else
                  _finalize_lucky_dual_display(*outputs, video_dir, [], preserve_timing=True))
        if loaded:
          _log('i feel lucky: reused previously verified tracks', LOG_INFO)
          _notify('Using your previously synced subtitles.')
          return
    return _acquire_lucky_subtitles(slots)
  finally:
    ACTIVE_LUCKY_REQUEST = None


def _acquire_lucky_subtitles(slots):
  global LUCKY_FLOW_ACTIVE
  video_dir, video_basename = _current_video_context()
  if not video_dir or not video_basename:
    _show_lucky_center_summary(__language__(33230), [__language__(33175)])
    return

  if len(slots) not in (1, 2):
    _show_lucky_center_summary(__language__(33230), [__language__(33240)])
    return

  _cleanup_generated_movie_sidecars(video_dir, video_basename)
  LUCKY_FLOW_ACTIVE = True
  _log('i feel lucky start: video_dir=%s video=%s' % (video_dir, video_basename), LOG_INFO)

  progress = _create_lucky_progress()
  smart_sync_temp_files = []
  lucky_cancel_token = '__lucky_cancelled__'
  lucky_timeout_token = LUCKY_TIMEOUT_TOKEN
  english_preview_confirmed_sync = False
  english_preview_tested = False
  smartsync_applied_any = False
  status_lines = []
  search_phase_timeout_seconds = 90
  search_deadline = LuckyDeadline(search_phase_timeout_seconds)
  search_phase_start = search_deadline.started_at
  search_phase_deadline_at = search_deadline.deadline_at
  search_phase_timeout_active = True
  _log('lucky pipeline plan: %s' % (lucky_decision_steps([slot.get('code', '') for slot in slots]),), LOG_DEBUG)

  def _status(line):
    text = _as_text(line).strip()
    if not text:
      return
    if len(status_lines) > 0 and status_lines[-1] == text:
      return
    status_lines.append(text)

  def _check_search_timeout():
    if not search_phase_timeout_active:
      return
    elapsed = time.monotonic() - search_phase_start
    if elapsed >= search_phase_timeout_seconds:
      _log('lucky search phase timeout after %.1f seconds' % (elapsed), LOG_WARNING)
      raise RuntimeError(lucky_timeout_token)

  def _step(percent, line1='', line2=''):
    if not _update_lucky_progress(progress, percent, line1, line2):
      raise RuntimeError(lucky_cancel_token)
    _check_search_timeout()

  def _sync_slot(slot, percent, force_apply=False):
    nonlocal progress, smartsync_applied_any
    _step(percent, __language__(33262) % (slot['label']))
    _close_progress(progress)
    progress = None
    slot['source_path'] = slot['path']
    analysis = slot.pop('analysis', None)
    try:
      if analysis is None:
        sync_apply = _run_lucky_smartsync_to_reference(english_reference_path, slot['path'], force_apply=force_apply)
      else:
        sync_apply = _run_lucky_smartsync_to_reference(english_reference_path, slot['path'], analysis=analysis)
    except JobCancelled:
      raise RuntimeError(lucky_cancel_token)
    progress = _create_lucky_progress()
    slot['timing'] = sync_apply.get('timing')
    slot['preview_ms'] = sync_apply.get('preview_ms', 0)
    if sync_apply.get('applied'):
      slot['path'] = sync_apply.get('path') or slot['path']
      slot['origin'] = 'smartsync'
      smartsync_applied_any = True
      smart_sync_temp_files.extend(sync_apply.get('temp_paths', []))

  def _confirm_uncertain_slot(slot):
    if not slot.get('path') or slot.get('timing') not in ('unverified', 'wrong_language'):
      return
    if slot.get('candidate'):
      slot.setdefault('rejected_candidates', set()).add(slot['candidate'])
    slot['unsynced_path'] = slot['path'] if slot['timing'] == 'unverified' else ''
    slot['path'] = ''
    slot['origin'] = 'missing'

  def _attempt_download_for_slot(slot, required_tiers, fallback_to_top, percent, status_label, delay_seconds,
                                 validate_candidate=None, deadline_at=None):
    def _progress_line(message):
      _step(percent, _lucky_search_reason(slot), message)

    excluded_candidates = set(slot.get('rejected_candidates', ()))
    if slot.get('candidate'):
      excluded_candidates.add(slot['candidate'])
    result = _download_best_result_for_language(
      video_dir,
      video_basename,
      slot['code'],
      language_label=slot['label'],
      required_tiers=required_tiers,
      fallback_to_top=fallback_to_top,
      notify_errors=False,
      max_write_attempts=8,
      request_delay_seconds=delay_seconds,
      max_provider_attempts=4 if validate_candidate else 2,
      retry_delay_seconds=0.95,
      progress_callback=_progress_line,
      progress_label=slot['label'],
      deadline_at=deadline_at or search_phase_deadline_at,
      validate_candidate=validate_candidate,
      excluded_candidates=excluded_candidates,
      progress=progress,
      search_reason=_lucky_search_reason(slot)
    )
    slot.setdefault('rejected_candidates', set()).update(result.get('rejected_candidates', ()))
    path = result.get('path')
    if not path:
      return False
    slot['path'] = path
    selected_result = result.get('result') or {}
    slot['candidate'] = (selected_result.get('provider_key'), selected_result.get('file_id'))
    sync_tier = _as_text(selected_result.get('sync_tier', 'unknown')).lower()
    if sync_tier not in ['exact', 'likely', 'unknown']:
      sync_tier = 'unknown'
    slot['origin'] = 'download_%s' % (sync_tier)
    slot['last_release'] = _as_text(selected_result.get('release_name', '')).strip()
    slot['last_tier'] = sync_tier
    return True

  try:
    _step(4, __language__(33236), __language__(33251))

    if len(slots) == 1:
      automatch = _auto_match_subtitles(video_dir, video_basename, target_slots=slots)
      local_path = (automatch.get('matched_slots') or {}).get(slots[0].get('slot'))
      if local_path:
        slots[0]['path'] = local_path
        slots[0]['origin'] = 'local_exact'
        _status('%s: local subtitle found (%s).' % (slots[0]['label'], os.path.basename(local_path)))
    else:
      automatch = _auto_match_subtitles(video_dir, video_basename)
      if automatch.get('subtitle1'):
        slots[0]['path'] = automatch.get('subtitle1')
        slots[0]['origin'] = 'local_exact'
        _status('%s: local subtitle found (%s).' % (slots[0]['label'], os.path.basename(automatch.get('subtitle1'))))
      if automatch.get('subtitle2'):
        slots[1]['path'] = automatch.get('subtitle2')
        slots[1]['origin'] = 'local_exact'
        _status('%s: local subtitle found (%s).' % (slots[1]['label'], os.path.basename(automatch.get('subtitle2'))))

    if _is_lucky_smartsync_enabled() and not _lucky_missing_slots(slots) and _current_video_file_path():
      _close_progress(progress)
      progress = None
      cached_reference = _find_embedded_english_reference()
      progress = _create_lucky_progress()
      embedded_track_found = getattr(_get_action_video_context(), 'embedded_english_track_found', False)
      if not cached_reference and not embedded_track_found:
        cached_reference = _pick_best_exact_local_language_match(video_dir, video_basename, 'en')
      if not cached_reference and not embedded_track_found and _is_lucky_allow_english_likely():
        cached_reference = _pick_best_local_likely_language_match(video_dir, video_basename, 'en')
      cached_paths = _load_lucky_timing_cache(slots, cached_reference) if cached_reference else None
      if cached_paths:
        finalized = (_finalize_lucky_single_display(cached_paths[0], video_dir, []) if len(slots) == 1 else
                     _finalize_lucky_dual_display(*cached_paths, video_dir, [], preserve_timing=True))
        if finalized:
          _log('lucky reused verified timing: %s' % video_basename, LOG_INFO)
          return

    for slot in slots:
      saved = os.path.join(video_dir, 'DualSubtitles', '%s.%s.smartsync.srt' % (video_basename, slot['code']))
      reuse_saved = slot['code'] != 'en' and _is_lucky_smartsync_enabled() and xbmcvfs.exists(saved)
      if slot['code'] == 'en' or reuse_saved:
        _close_progress(progress)
        progress = None
        embedded = _find_embedded_english_reference()
        progress = _create_lucky_progress()
        if embedded and reuse_saved:
          try:
            analysis = _run_smart_sync_local(embedded, saved, progress=progress, prefer_simple_alignment=True)
          except JobCancelled:
            raise
          except Exception as exc:
            _log('Could not reuse saved subtitle %s: %s' % (saved, exc), LOG_WARNING)
            continue
          if analysis.get('raw_sections', {}).get('verified') and not analysis.get('same_dialogue'):
            slot.update(path=saved, origin='local_synced', analysis=analysis)
        elif embedded:
          slot.update(path=embedded, origin='embedded', timing='aligned')

    if _is_lucky_download_enabled():
      for slot in _lucky_missing_slots(slots):
        status_line = _lucky_search_reason(slot)
        _step(18, status_line)
        downloaded = _attempt_download_for_slot(
          slot,
          required_tiers=['exact', 'likely'],
          fallback_to_top=False,
          percent=26,
          status_label=status_line,
          delay_seconds=0.0
        )
        if downloaded:
          release_name = _as_text(slot.get('last_release', '')).strip() or os.path.basename(_as_text(slot.get('path', '')))
          tier_text = _as_text(slot.get('last_tier', 'unknown')).upper()
          _status('%s: downloaded %s candidate (%s).' % (slot['label'], tier_text, release_name))
          _step(34, __language__(33242) % (slot['label']), '%s [%s]' % (release_name, tier_text))

    english_reference_path = ''
    english_reference_tier = ''
    rejected_english_reference_path = ''
    needs_english_reference = bool(_lucky_missing_slots(slots)) or (
      _is_lucky_smartsync_enabled() and
      any(_canonicalize_language_code(slot.get('code', '')) != 'en' for slot in slots)
    )

    if needs_english_reference:
      _step(42, __language__(33261))

      def _english_progress(message):
        _step(46, __language__(33261), message)

      _close_progress(progress)
      progress = None
      english_reference = _find_lucky_english_reference(
          video_dir, video_basename, request_delay_seconds=0.0,
          allow_unknown_download=False, allow_unknown_local=False,
          progress_callback=_english_progress, deadline_at=search_phase_deadline_at)
      progress = _create_lucky_progress()
      english_reference_path = english_reference.get('path')
      english_reference_tier = _as_text(english_reference.get('tier', '')).lower()

      if english_reference_path:
        _status('English reference found (%s).' % (_as_text(english_reference_tier or 'likely').upper()))
        _step(52, __language__(33245) % (_as_text(english_reference_tier or 'likely').upper()))
      else:
        _status('No reliable English reference found.')
        _step(52, __language__(33246))

    # Interactive previews and timing analysis have their own cancellation.
    search_phase_timeout_active = False

    can_use_reference_for_sync = english_reference_tier in ['exact', 'likely', 'embedded']
    should_test_english_reference = False
    if english_reference_path and can_use_reference_for_sync and english_reference_tier != 'embedded':
      should_test_english_reference = _is_lucky_prompt_english_test_enabled() and _is_lucky_strict_english_preview_enabled()

    while should_test_english_reference and english_reference_path and can_use_reference_for_sync:
      _close_progress(progress)
      progress = None
      preview_result = _run_lucky_english_sync_preview(english_reference_path)
      if preview_result.get('started'):
        english_preview_tested = True
        _focus_video_for_lucky_preview(preview_result.get('state'))
        _log('lucky english preview started: reference=%s' % (english_reference_path), LOG_INFO)
        _let_lucky_preview_play(5000)
        preview_selection = 'cancel'
        try:
          preview_selection = _show_lucky_english_preview_dialog(english_reference_path)
        finally:
          try:
            _restore_lucky_preview_state(preview_result.get('state'))
            _log('lucky english preview restore complete', LOG_INFO)
          except Exception:
            pass

        if preview_selection == 'cancel':
          raise RuntimeError(lucky_cancel_token)

        if preview_selection == 'sync':
          english_preview_confirmed_sync = True
        else:
          rejected_english_reference_path = english_reference_path
          _log('lucky english reference rejected by user after preview', LOG_INFO)
          selected = __msg_box__.select(
            'The English reference is out of sync. Choose another reference.',
            [__language__(33133), 'Choose an English subtitle file...', 'Find and download English subtitles...']
          )
          if selected == 1:
            replacement, _ = _browse_for_subtitle('Choose an English subtitle that matches the video', video_dir)
          elif selected == 2:
            replacement = _run_download_for_language(video_dir, video_basename, 'en', 'English')
          else:
            raise RuntimeError(lucky_cancel_token)
          if not replacement:
            raise RuntimeError(lucky_cancel_token)
          english_reference_path = replacement
          english_reference_tier = 'likely'
          continue
      else:
        raise RuntimeError(lucky_cancel_token)
      progress = _create_lucky_progress()
      paused_now = _pause_lucky_background_playback()
      if paused_now:
        _status('Playback paused after English preview.')
        _step(68, __language__(33264), 'Playback paused for Lucky processing')
      else:
        _step(68, __language__(33264))
      break

    if _is_lucky_smartsync_enabled() and english_reference_path and can_use_reference_for_sync:
      for slot in slots:
        slot_path = slot.get('path')
        if not slot_path:
          continue
        if slot_path.lower() == english_reference_path.lower():
          slot['timing'] = 'aligned'
          continue
        if _canonicalize_language_code(slot.get('code', '')) == 'en':
          continue
        _sync_slot(slot, 72, force_apply=english_preview_confirmed_sync)

    if _is_lucky_smartsync_enabled() and english_reference_path and can_use_reference_for_sync:
      search_phase_timeout_active = False
      for slot in slots:
        if _canonicalize_language_code(slot.get('code', '')) == 'en':
          continue
        if slot.get('path') and slot.get('timing') not in ('unverified', 'wrong_language'):
          continue
        if _is_lucky_download_enabled():
          def validate_alternative(path):
            analysis = _run_smart_sync_local(english_reference_path, path, progress=progress, prefer_simple_alignment=True)
            if analysis.get('same_dialogue'):
              return False
            if analysis.get('raw_sections', {}).get('verified') or _lucky_correction_is_verified(analysis):
              slot['analysis'] = analysis
              return True
            return False

          try:
            found = _attempt_download_for_slot(
              slot, ['exact', 'likely', 'unknown'], True, 76, 'Trying another %s subtitle' % slot['label'], 0,
              validate_candidate=validate_alternative, deadline_at=LuckyDeadline(search_phase_timeout_seconds).deadline_at
            )
          except JobCancelled:
            raise RuntimeError(lucky_cancel_token)
          except RuntimeError as exc:
            if _as_text(exc) != lucky_timeout_token:
              raise
            found = False
          if found:
            _sync_slot(slot, 78)
        _confirm_uncertain_slot(slot)

    unknown_candidates_by_slot = {}
    if len(_lucky_missing_slots(slots)) > 0 and _is_lucky_download_enabled():
      fallback_deadline_at = LuckyDeadline(search_phase_timeout_seconds).deadline_at
      for missing_slot in _lucky_missing_slots(slots):
        slot_key = _as_text(missing_slot.get('slot', missing_slot.get('code', ''))).strip() or missing_slot.get('code', '')
        unknown_candidates = _collect_lucky_unknown_candidates(
          video_dir,
          video_basename,
          missing_slot.get('code', ''),
          max_candidates=3,
          deadline_at=fallback_deadline_at,
          progress=progress,
          search_reason=_lucky_search_reason(missing_slot),
          excluded_candidates=missing_slot.get('rejected_candidates', ())
        )
        unknown_candidates_by_slot[slot_key] = unknown_candidates
        _log(
          'lucky dual unknown fallback candidates: language=%s count=%d'
          % (missing_slot.get('code', ''), len(unknown_candidates)),
          LOG_INFO
        )

    # Disable search-phase timeout before AI translation — translation can
    # legitimately take several minutes for long subtitle files.
    search_phase_timeout_active = False

    if len(_lucky_missing_slots(slots)) > 0 and _is_lucky_download_enabled():
      _step(88, __language__(33260))
      _close_progress(progress)
      progress = None

      for slot in _lucky_missing_slots(slots):
        slot_key = _as_text(slot.get('slot', slot.get('code', ''))).strip() or slot.get('code', '')
        remaining = list(unknown_candidates_by_slot.get(slot_key, []))
        risky_path = ''
        while remaining:
          _close_progress(progress)
          progress = None
          risky_candidate = _prompt_lucky_unknown_candidate(
            slot['label'], remaining, video_basename, reason=_lucky_search_reason(slot, results=True))
          if not risky_candidate:
            _log('lucky user skipped risky candidates for %s' % (slot.get('code', 'target')), LOG_WARNING)
            break

          progress = _create_lucky_progress()
          _step(89, __language__(33265), 'Downloading selected %s subtitle...' % (slot['label']))
          try:
            risky_path = _download_lucky_selected_candidate(
              video_dir, video_basename, slot, risky_candidate,
              deadline_at=LuckyDeadline(search_phase_timeout_seconds).deadline_at,
              progress=progress
            )
          except SubtitleLanguageMismatch as exc:
            remaining = [candidate for candidate in remaining
                         if (candidate.get('provider_key'), candidate.get('file_id')) !=
                            (risky_candidate.get('provider_key'), risky_candidate.get('file_id'))]
            _close_progress(progress)
            progress = None
            _notify(_as_text(exc), NOTIFY_WARNING)
            _log('lucky risky candidate rejected: release=%s error=%s' %
                 (risky_candidate.get('release_name', ''), exc), LOG_WARNING)
            continue
          if not risky_path:
            _step(90, __language__(33265), __language__(33301) % (slot['label']))
          break
        if not risky_path:
          continue

        slot['path'] = risky_path
        slot['origin'] = 'download_unknown_user'
        _log(
          'lucky user-selected risky candidate: language=%s provider=%s release=%s reason=%s'
          % (
            slot.get('code', ''),
            _as_text(risky_candidate.get('provider', 'provider')),
            _as_text(risky_candidate.get('release_name', 'subtitle')),
            _as_text(risky_candidate.get('risk_reason', __language__(33284)))
          ),
          LOG_WARNING
        )
        _status('%s: selected risky candidate (%s).' % (slot['label'], _as_text(risky_candidate.get('release_name', 'subtitle'))))
        _step(90, __language__(33265), 'Downloaded selected %s subtitle.' % (slot['label']))

        if _is_lucky_smartsync_enabled() and english_reference_path and can_use_reference_for_sync and risky_path.lower() != english_reference_path.lower():
          _log('lucky dual smartsync start for %s using reference=%s target=%s' % (slot.get('label', slot.get('code', 'target')), english_reference_path, risky_path), LOG_INFO)
          _sync_slot(slot, 91, force_apply=True)
          _confirm_uncertain_slot(slot)

      if progress is None:
        progress = _create_lucky_progress()
      _step(90, __language__(33265))

    if _lucky_missing_slots(slots):
      _close_progress(progress)
      progress = None
      if not _recover_lucky_subtitles(
          slots, video_dir, video_basename,
          english_reference_path if can_use_reference_for_sync else '',
          smart_sync_temp_files
      ):
        _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
        return
      progress = _create_lucky_progress()

    _step(94, __language__(33265))
    subtitle1 = slots[0].get('path')
    subtitle2 = slots[1].get('path') if len(slots) > 1 else None

    if not subtitle1 or (len(slots) > 1 and not subtitle2):
      missing_labels = []
      if not subtitle1:
        missing_labels.append(slots[0].get('label', slots[0].get('code', '')))
        _notify_lucky_missing_language_subtitles(slots[0].get('label', slots[0].get('code', '')))
      if len(slots) > 1 and not subtitle2:
        missing_labels.append(slots[1].get('label', slots[1].get('code', '')))
        _notify_lucky_missing_language_subtitles(slots[1].get('label', slots[1].get('code', '')))
      missing_text = ', '.join([label for label in missing_labels if label]).strip()
      if not missing_text:
        missing_text = 'unknown'
      _log('i feel lucky strict mode stop: missing=%s' % (missing_text), LOG_WARNING)
      _close_progress(progress)
      progress = None
      missing_message = (__language__(33281) % (missing_text)) if len(slots) == 1 else (__language__(33267) % (missing_text))
      _status(missing_message)
      _show_lucky_center_summary(
        __language__(33230),
        _build_lucky_dual_result_summary(
          slots,
          english_preview_tested=english_preview_tested,
          english_preview_in_sync=english_preview_confirmed_sync,
          smartsync_applied=smartsync_applied_any,
          overall_success=False
        )
      )
      _offer_lucky_recovery_actions(missing_text)
      _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
      return

    _step(95, 'Loading subtitles...' if len(slots) == 1 else 'Combining the two subtitle tracks...')
    if len(slots) == 1:
      finalized = _finalize_lucky_single_display(subtitle1, video_dir, smart_sync_temp_files)
    else:
      finalized = _finalize_lucky_dual_display(
        subtitle1, subtitle2, video_dir, smart_sync_temp_files,
        preserve_timing=bool(_is_lucky_smartsync_enabled() and english_reference_path and can_use_reference_for_sync)
      )

    if finalized:
      _step(100, 'Subtitles ready.')
      if can_use_reference_for_sync and (english_reference_tier in ('exact', 'embedded') or english_preview_confirmed_sync):
        _save_lucky_timing_cache(slots, english_reference_path)
      _status((__language__(33280) % (_lucky_slot_label(slots[0]))) if len(slots) == 1 else __language__(33238))
      _close_progress(progress)
      progress = None
      _show_lucky_center_summary(
        __language__(33230),
        _build_lucky_dual_result_summary(
          slots,
          english_preview_tested=english_preview_tested,
          english_preview_in_sync=english_preview_confirmed_sync,
          smartsync_applied=smartsync_applied_any,
          overall_success=True
        )
      )
    else:
      _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
      _status(__language__(33241))
      _close_progress(progress)
      progress = None
      _show_lucky_center_summary(
        __language__(33230),
        _build_lucky_dual_result_summary(
          slots,
          english_preview_tested=english_preview_tested,
          english_preview_in_sync=english_preview_confirmed_sync,
          smartsync_applied=smartsync_applied_any,
          overall_success=False
        )
      )
  except RuntimeError as exc:
    exc_text = _as_text(exc)
    if isinstance(exc, JobCancelled) or exc_text == lucky_cancel_token:
      _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
      _close_progress(progress)
      progress = None
      _show_lucky_center_summary(__language__(33230), ['Subtitle search cancelled.'])
      return
    if exc_text == lucky_timeout_token:
      _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
      _log('i feel lucky search phase timed out after %d seconds' % (search_phase_timeout_seconds), LOG_WARNING)
      _status('Search timed out after %d seconds.' % (search_phase_timeout_seconds))
      _close_progress(progress)
      _show_lucky_center_summary(
        __language__(33230),
        _build_lucky_dual_result_summary(
          slots,
          english_preview_tested=english_preview_tested,
          english_preview_in_sync=english_preview_confirmed_sync,
          smartsync_applied=smartsync_applied_any,
          overall_success=False
        )
      )
      return
    _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
    _log('i feel lucky runtime error: %s' % (exc), LOG_WARNING)
    _show_lucky_center_summary(
      __language__(33230),
      _build_lucky_dual_result_summary(
        slots,
        english_preview_tested=english_preview_tested,
        english_preview_in_sync=english_preview_confirmed_sync,
        smartsync_applied=smartsync_applied_any,
        overall_success=False
      )
    )
  except Exception as exc:
    _cleanup_lucky_temp_sync_files(smart_sync_temp_files)
    _log('i feel lucky unexpected error: %s' % (exc), LOG_ERROR)
    _show_lucky_center_summary(
      __language__(33230),
      _build_lucky_dual_result_summary(
        slots,
        english_preview_tested=english_preview_tested,
        english_preview_in_sync=english_preview_confirmed_sync,
        smartsync_applied=smartsync_applied_any,
        overall_success=False
      )
    )
  finally:
    LUCKY_FLOW_ACTIVE = False
    _close_progress(progress)

def _run_i_feel_lucky_single_flow():
  slot = _build_lucky_single_target_slot()
  if not slot:
    _show_lucky_center_summary(__language__(33230), [__language__(33279)])
    return
  _run_lucky_acquisition([slot])

def _run_i_feel_lucky_flow():
  slots = _build_lucky_target_slots()
  if len(slots) == 2:
    _run_lucky_acquisition(slots)
    return
  single_slot = _build_lucky_single_target_slot()
  if single_slot and single_slot.get('code'):
    _log('i feel lucky dual: only 1 language configured, falling back to single flow', LOG_INFO)
    _run_lucky_acquisition([single_slot])
    return
  _show_lucky_center_summary(__language__(33230), [__language__(33240)])

def _run_dual_subtitle_flow():
  video_dir, video_basename = _current_video_context()
  _cleanup_generated_movie_sidecars(video_dir, video_basename)
  start_dir = _resolve_start_dir(video_dir)

  subtitle1 = None
  subtitle2 = None
  subtitle1_dir = ''
  force_manual_both = False
  smart_sync_temp_files = []

  automatch = _auto_match_subtitles(video_dir, video_basename)
  download_attempt = _attempt_auto_download_for_automatch(automatch, video_dir, video_basename)
  if download_attempt.get('applied'):
    automatch['subtitle1'] = download_attempt.get('subtitle1')
    automatch['subtitle2'] = download_attempt.get('subtitle2')
    automatch = _refresh_automatch_mode_from_slots(automatch)

  _log('dual flow start: video_dir=%s video_basename=%s start_dir=%s automatch_mode=%s' % (video_dir, video_basename, start_dir, automatch['mode']), LOG_DEBUG)
  if automatch['mode'] == 'full':
    subtitle1 = automatch['subtitle1']
    subtitle2 = automatch['subtitle2']
    subtitle1_dir = os.path.dirname(subtitle1)
    _notify(__language__(33035) % (automatch['language1_label'], automatch['language2_label']), NOTIFY_INFO)

  elif automatch['mode'] == 'partial':
    _notify(__language__(33036) % (automatch['found_label'], automatch['missing_label']), NOTIFY_WARNING)
    _notify_manual_translation_hint()
    partial_behavior = _get_partial_match_behavior()

    if partial_behavior == 'manual_both':
      _notify(__language__(33044), NOTIFY_INFO)
      force_manual_both = True

    elif partial_behavior == 'auto_use':
      if automatch['missing'] == 'subtitle2':
        subtitle1 = automatch['subtitle1']
        subtitle1_dir = os.path.dirname(subtitle1)
        title2 = __language__(33006) + ' ' + __language__(33009)
        subtitle2, _ = _browse_for_subtitle(title2, subtitle1_dir)
        if subtitle2 is None and _is_second_subtitle_required():
          _notify(__language__(33040), NOTIFY_WARNING)
          return
      else:
        subtitle2 = automatch['subtitle2']
        browse_dir = os.path.dirname(subtitle2)
        subtitle1, subtitle1_dir = _browse_for_subtitle(__language__(33005), browse_dir)
        if subtitle1 is None:
          if _is_second_subtitle_required():
            _notify(__language__(33040), NOTIFY_WARNING)
            return
          subtitle1 = subtitle2
          subtitle2 = None
          subtitle1_dir = browse_dir

    else:
      message = __language__(33014) % (automatch['found_label'], automatch['missing_label'])
      if __msg_box__.yesno(__scriptname__, message):
        if automatch['missing'] == 'subtitle2':
          subtitle1 = automatch['subtitle1']
          subtitle1_dir = os.path.dirname(subtitle1)
          title2 = __language__(33006) + ' ' + __language__(33009)
          subtitle2, _ = _browse_for_subtitle(title2, subtitle1_dir)
          if subtitle2 is None and _is_second_subtitle_required():
            _notify(__language__(33040), NOTIFY_WARNING)
            return
        else:
          subtitle2 = automatch['subtitle2']
          browse_dir = os.path.dirname(subtitle2)
          subtitle1, subtitle1_dir = _browse_for_subtitle(__language__(33005), browse_dir)
          if subtitle1 is None:
            if _is_second_subtitle_required():
              _notify(__language__(33040), NOTIFY_WARNING)
              return
            subtitle1 = subtitle2
            subtitle2 = None
            subtitle1_dir = browse_dir
      else:
        _notify(__language__(33044), NOTIFY_INFO)
        force_manual_both = True

  elif automatch['mode'] == 'ambiguous':
    _notify(__language__(33038), NOTIFY_WARNING)

  elif automatch['mode'] == 'none':
    _notify(__language__(33037), NOTIFY_WARNING)
    _notify_manual_translation_hint()

  apply_no_match_behavior = automatch['mode'] == 'none'
  if subtitle1 is None and subtitle2 is None:
    subtitle1, subtitle2, subtitle1_dir = _pick_subtitles_with_settings(
      start_dir,
      apply_no_match_behavior=apply_no_match_behavior,
      force_manual_both=force_manual_both
    )
    if subtitle1 is None:
      _log('dual flow ended without subtitle selection', LOG_INFO)
      return

  if subtitle1 is None:
    return

  subtitle1, subtitle2, smart_sync_temp_files = _maybe_run_smart_sync(subtitle1, subtitle2, video_dir, start_dir)
  if subtitle1 is None:
    return

  _finalize_selected_subtitle_paths(
    subtitle1,
    subtitle2,
    subtitle1_dir=subtitle1_dir,
    smart_sync_temp_files=smart_sync_temp_files
  )

def _run_change_subtitle_pair_action():
  video_dir, video_basename = _current_video_context()
  if not video_dir or not video_basename:
    _notify(__language__(33314), NOTIFY_WARNING)
    return

  corrected = [path for path in _list_srt_files(os.path.join(video_dir, 'DualSubtitles'), include_generated=True)
               if path.lower().endswith('.smartsync.srt') and subtitle_matches_video(video_basename, path)]
  subtitle_paths = [
    path for path in _list_srt_files(video_dir, include_generated=True)
    if subtitle_matches_video(video_basename, path)
  ]
  entries = []
  for path in dict.fromkeys(corrected + subtitle_paths):
    if path.lower().endswith('..srt'):
      continue
    code = _detect_language_from_filename(path) or _detect_language_from_content(path) or 'unk'
    entries.append({'path': path, 'code': code, 'language': _language_display_name(code), 'synced': path in corrected})
  embedded = _find_embedded_english_reference()
  if embedded:
    entries.append({'path': embedded, 'code': 'en', 'language': _language_display_name('en'), 'embedded': True})

  pairs = build_subtitle_pairs(entries, (
    _parse_language_code('preferred_language_1'),
    _parse_language_code('preferred_language_2'),
  ))
  for entry, label in zip(entries, build_choice_labels(entries, video_basename)):
    entry['label'] = label
  options = ['%s + %s' % (first['label'], second['label']) for first, second in pairs]
  options.extend('%s only' % item['label'] for item in entries)
  if embedded:
    options.append('Extract English from video')
  options.append('Search subtitles online')
  selected = __msg_box__.select('Choose subtitles for this video', options)
  if selected is None or not 0 <= selected < len(options):
    return
  if selected >= len(pairs) + len(entries):
    if embedded and selected == len(pairs) + len(entries):
      if _extract_full_embedded_english():
        return _run_change_subtitle_pair_action()
      return
    return _run_manual_download_action()
  if selected >= len(pairs):
    return _finalize_lucky_single_display(entries[selected - len(pairs)]['path'], video_dir, [])
  first, second = pairs[selected]
  if first['path'] == embedded:
    first, second = second, first
  if second['path'] == embedded and not first['path'].lower().endswith('.smartsync.srt'):
    sync = _run_lucky_smartsync_to_reference(embedded, first['path'])
    if sync.get('timing') not in ('synced', 'aligned'):
      if not __msg_box__.yesno(__scriptname__, 'Timing could not be verified. Show this pair with its original timing?'):
        return
    first = dict(first, path=sync.get('path') or first['path'])
  return _finalize_selected_subtitle_paths(
    first['path'], second['path'], subtitle1_dir=video_dir, preserve_timing=second['path'] == embedded,
  )

action = params.get('action', 'search')
ACTION_STARTED_AT = time.monotonic()

if action != 'search' and action != 'manualsearch':
  _remember_main_action(action)

if action == 'manualsearch':
  Search()

elif action == 'search':
  Search()

elif action == 'browsedual':
  _ensure_runtime_bootstrap()
  _run_dual_subtitle_flow()

elif action == 'changepair':
  _ensure_runtime_bootstrap()
  _run_change_subtitle_pair_action()

elif action == 'downloadmanual':
  _ensure_runtime_bootstrap()
  _run_manual_download_action()

elif action == 'ifeelluckysingle':
  _ensure_runtime_bootstrap()
  _run_i_feel_lucky_single_flow()

elif action == 'ifeelluckydual' or action == 'ifeellucky':
  _ensure_runtime_bootstrap()
  _run_i_feel_lucky_flow()

elif action == 'downloadpick':
  _ensure_runtime_bootstrap()
  _run_manual_download_pick_action()

elif action == 'smartsyncmanual':
  _ensure_runtime_bootstrap()
  _run_manual_smart_sync_action()

elif action == 'translatemanual':
  _ensure_runtime_bootstrap()
  _run_manual_translation_action()

elif action == 'restorebackup':
  _ensure_runtime_bootstrap()
  _run_restore_backup_action()

elif action == 'settings':
  __addon__.openSettings()
  _log('settings opened', LOG_DEBUG)

else:
  Search()

_log_timing('full_action', ACTION_STARTED_AT, 'action=%s' % (action))
xbmcplugin.endOfDirectory(int(sys.argv[1]))
