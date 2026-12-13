import unittest
from unittest.mock import patch
from resources.lib import pysubs2, smartsync
from resources.lib.smartsync_progress import SmartSyncProgress
from resources.lib.subtitle_pair_picker import build_choice_labels


class SampledSyncTests(unittest.TestCase):
    def test_corrects_the_full_track_with_registered_progress_stage(self):
        reference, target = pysubs2.SSAFile(), pysubs2.SSAFile()
        for index in range(20):
            reference.events.append(pysubs2.SSAEvent(start=index*10000, end=index*10000+2000, text='Line %d' % index))
            target.events.append(pysubs2.SSAEvent(start=index*10000, end=index*10000+2000, text='Line %d' % index))
        progress = SmartSyncProgress()
        with patch.object(smartsync, 'sync_local', return_value={'knots': [{'time': 0, 'offset': 1000, 'count': 10}]}):
            result = smartsync.sync_local_sampled_reference(reference, target, [(0, 100000)], progress_callback=progress.report)
        self.assertEqual(len(result['synced_subs'].events), 20)
        self.assertEqual(result['synced_subs'].events[-1].start, target.events[-1].start + 1000)
        self.assertEqual(progress.snapshot()[0], 'adjust')

    def test_too_few_sampled_cues_do_not_return_a_partial_track(self):
        subs = pysubs2.SSAFile()
        subs.events.append(pysubs2.SSAEvent(start=0, end=1000, text='One line'))
        with self.assertRaises(RuntimeError):
            smartsync.sync_local_sampled_reference(subs, subs, [(0, 5000)])

    def test_pair_labels_stay_short_and_distinguish_versions(self):
        entries = [
            {'path': '/tv/Show.nl.srt', 'code': 'nl', 'language': 'Dutch'},
            {'path': '/tv/Show.nl.smartsync.srt', 'code': 'nl', 'language': 'Dutch', 'synced': True},
            {'path': '/tv/Show.ru.srt', 'code': 'ru', 'language': 'Russian'},
        ]
        self.assertEqual(['Dutch (nl)', 'Dutch (SmartSync)', 'Russian'], build_choice_labels(entries, 'Show'))


if __name__ == '__main__':
    unittest.main()
