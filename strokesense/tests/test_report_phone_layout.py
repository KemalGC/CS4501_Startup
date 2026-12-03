"""Phone layout is additive: desktop markup, coaching hooks and charts stay as they were."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from strokesense import dominant, kinematics, report, strokes
from strokesense.crew import Rower
from strokesense.pose import PoseResult
from synthetic import make_rower


def _chart(kind):
    return lambda *args, phone=False, **kwargs: f"data:image/png;base64,{kind}{'PHONE' if phone else 'DESK'}"


class PhoneLayoutTests(unittest.TestCase):
    def build(self, n=8):
        kp, fps = make_rower(rate=32, n_strokes=6)
        k = kinematics.build(kp, fps)
        found, handle = strokes.analyse(k)
        rowers = []
        for i in range(n):
            r = Rower(i, seat=f'Selected {i+1}', k=k, strokes=copy.deepcopy(found), handle=handle)
            r.summary = strokes.summarise(r.strokes)
            r.sync_ms = (-1) ** i * (10 + 5 * i)
            rowers.append(r)
        sync = {'crew_spread_ms': 25, 'per_seat': {r.seat: {'mean_ms': r.sync_ms, 'sd_ms': 9} for r in rowers}}
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / 'report.html'
        with patch.object(report, 'chart_sequencing', _chart('SEQ')), \
             patch.object(report, 'chart_trunk', _chart('TRUNK')), \
             patch.object(report, 'chart_sync', _chart('SYNC')):
            report.build_html('Synthetic', PoseResult(fps, len(kp), 640, 480, {}), rowers, sync, {}, out)
        return out

    def test_seat_cards_keep_the_structure_coaching_enrichment_reads(self):
        soup = BeautifulSoup(self.build().read_text(), 'html.parser')
        seats = [card for card in soup.select('section.card')
                 if card.find('header', recursive=False) is not None
                 and card.header.find('h2', recursive=False) is not None
                 and card.header.h2.get_text().startswith('Selected')]
        self.assertEqual([c.header.h2.get_text() for c in seats], [f'Selected {i+1}' for i in range(8)])
        for card in seats:
            self.assertIsNotNone(card.find('ul', class_='issues', recursive=False))

    def test_phone_only_additions_are_marked_and_collapsed_by_default_for_crews(self):
        body = self.build().read_text()
        soup = BeautifulSoup(body, 'html.parser')
        self.assertIn('.phone-only,.rower-sub,.rower-tap,.rower-toggle,.cv-toggle,.cv-more{display:none}', body)
        self.assertIn('phone-only', soup.find('section', attrs={'aria-label': 'Crew at a glance'})['class'])
        self.assertIn('phone-only', soup.select_one('section.note')['class'])
        self.assertEqual(len(soup.select('.glance-list li')), 8)
        self.assertFalse(any(box.has_attr('checked') for box in soup.select('input.rower-toggle')))

    def test_single_rower_card_starts_open(self):
        soup = BeautifulSoup(self.build(n=1).read_text(), 'html.parser')
        self.assertTrue(soup.select_one('input.rower-toggle').has_attr('checked'))
        self.assertIsNone(soup.select_one('.glance'))

    def test_desktop_keeps_original_charts_and_phones_get_narrow_variants(self):
        soup = BeautifulSoup(self.build().read_text(), 'html.parser')
        pictures = soup.select('picture')
        self.assertEqual(len(pictures), 8 * 2 + 1)
        for picture in pictures:
            self.assertTrue(picture.img['src'].endswith('DESK'))
            self.assertEqual(picture.source['media'], '(max-width:600px)')
            self.assertTrue(picture.source['srcset'].endswith('PHONE'))

    def test_validation_block_keeps_every_line_and_hides_its_phone_toggle(self):
        out = self.build()
        before = out.read_text()
        metrics = {'sync': {'crew_selection': {'frames_with_group': 9, 'excluded_detections': 2}},
                   'rowers': [{'seat': 'Selected 1', 'summary': {'n_strokes': 6, 'tracking': {'observed_frames': 9}}}]}
        dominant.decorate_report(out, metrics, {'sampled_frames': 10})
        section = BeautifulSoup(out.read_text(), 'html.parser').select_one('section.crew-validation')
        self.assertIn('This does not validate the truth of every prediction.', section.get_text())
        self.assertIn('IDs indicate model tracks', section.get_text())
        self.assertEqual(section.select_one('input.cv-toggle')['style'], 'display:none')
        self.assertEqual(section.select_one('label.cv-more')['style'], 'display:none')
        self.assertEqual(len(section.select('.cv-detail')), 3)
        self.assertIn(before.split('<body>', 1)[1], out.read_text())


if __name__ == '__main__':
    unittest.main()
