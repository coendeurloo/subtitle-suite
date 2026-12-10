"""Restore a Subtitle Suite selection once when Kodi opens the video again."""
import xbmc
import xbmcaddon
import xbmcvfs

from resources.lib import playback_choice


class SubtitlePlayer(xbmc.Player):
    def onAVStarted(self):
        try:
            video = self.getPlayingFile()
            path = playback_choice.lookup(profile, video)
            if path and self.isPlayingVideo() and self.getPlayingFile() == video:
                self.setSubtitles(path)
                self.showSubtitles(True)
                xbmc.log('[Subtitle Suite] Restored saved subtitle choice', xbmc.LOGINFO)
        except Exception as exc:
            xbmc.log('[Subtitle Suite] Could not restore subtitle choice: %s' % exc, xbmc.LOGWARNING)


if __name__ == '__main__':
    profile = xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('profile'))
    monitor = xbmc.Monitor()
    player = SubtitlePlayer()
    xbmc.log('[Subtitle Suite] Playback monitor started', xbmc.LOGINFO)
    while not monitor.waitForAbort(60):
        pass
