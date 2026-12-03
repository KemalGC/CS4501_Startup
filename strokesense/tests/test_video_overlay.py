"""Regression coverage for the annotated video's concise overlay."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from strokesense import render


class VideoOverlayTests(unittest.TestCase):
    def test_crew_overlay_retains_metrics_and_badges_without_methodology_footer(self):
        # Exercise the actual renderer on synthetic frames, without running
        # inference, creating media files, or invoking an encoder.
        rowers = [SimpleNamespace(tid=0, seat='R1', strokes=[]),
                  SimpleNamespace(tid=1, seat='R2', strokes=[])]
        pose = SimpleNamespace(width=1280, height=720, fps=10., start=0.,
                               stride=3, tracks={
                                   0: {'frames': np.array([0, 1]),
                                       'boxes': np.array([[50, 100, 100, 200],
                                                          [52, 100, 102, 200]])},
                                   1: {'frames': np.array([0, 1]),
                                       'boxes': np.array([[150, 100, 200, 200],
                                                          [152, 100, 202, 200]])},
                               })
        sync = {'crew_selection': {'selected': True},
                'per_seat': {'R1': {'mean_ms': -25.}, 'R2': {'mean_ms': 75.}}}
        writer = Mock()
        frames = [(i, np.zeros((720, 1280, 3), dtype=np.uint8)) for i in range(2)]
        out = Path('annotated.mp4')
        with patch.object(render, '_ffmpeg', return_value='ffmpeg'), \
                patch.object(render, '_open_writer', return_value=(writer, Path('temporary.mp4'))), \
                patch.object(render, '_finalise', return_value=out), \
                patch.object(render, 'iter_frames', return_value=iter(frames)), \
                patch.object(render, 'draw_rower') as poses, \
                patch.object(render, 'draw_track_badge') as badges, \
                patch.object(render.cadence, 'estimate', return_value={'rate_spm': 22.4}), \
                patch.object(render, '_txt') as text:
            self.assertEqual(render.render_video('source.mp4', pose, rowers, out, sync), out)
        labels = [call.args[1] for call in text.call_args_list]
        self.assertEqual(labels, [
            'StrokeSense   shared boat ~22.4 spm',
            '    R1  catch  25 ms early',
            '    R2  catch  75 ms late',
            'ANALYZED CREW | 2/2 observed | source 0.00s',
            'StrokeSense   shared boat ~22.4 spm',
            '    R1  catch  25 ms early',
            '    R2  catch  75 ms late',
            'ANALYZED CREW | 2/2 observed | source 0.10s',
        ])
        self.assertEqual(poses.call_count, 4)
        self.assertEqual(badges.call_count, 4)
        self.assertEqual(writer.write.call_count, 2)
        writer.release.assert_called_once()


if __name__ == '__main__':
    unittest.main()
