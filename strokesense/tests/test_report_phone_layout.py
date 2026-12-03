"""Phone layout is CSS/markup only: desktop markup, coaching hooks and charts stay as they were.

Standard library only, so it runs in the offline-quality CI job (no bs4 there).
"""
import copy
from html.parser import HTMLParser
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from strokesense import dominant, kinematics, report, strokes
from strokesense.crew import Rower
from strokesense.pose import PoseResult
from synthetic import make_rower

VOID = {'input', 'img', 'source', 'br', 'meta', 'link', 'hr'}


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.children, self.text = tag, dict(attrs), parent, [], ''

    @property
    def classes(self):
        return (self.attrs.get('class') or '').split()

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def kids(self, tag):
        return [c for c in self.children if c.tag == tag]

    def all_text(self):
        return self.text + ''.join(c.all_text() for c in self.children)


class Tree(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.root = self.cur = Node('root', {}, None)
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.cur)
        self.cur.children.append(node)
        if tag not in VOID:
            self.cur = node

    def handle_endtag(self, tag):
        node = self.cur
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.cur = node.parent

    def handle_data(self, data):
        self.cur.text += data

    def find(self, tag=None, cls=None, **attrs):
        return [n for n in self.root.walk()
                if (tag is None or n.tag == tag) and (cls is None or cls in n.classes)
                and all(n.attrs.get(k.replace('_', '-')) == v for k, v in attrs.items())]


def _chart(kind):
    # Strict signature: any new chart variant or argument fails loudly.
    return lambda *args: f"data:image/png;base64,{kind}"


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
        tree = Tree(self.build().read_text())
        seats = []
        for card in tree.find('section', cls='card'):
            headers = card.kids('header')
            titles = headers[0].kids('h2') if headers else []
            if titles and titles[0].all_text().startswith('Selected'):
                seats.append(card)
                self.assertTrue([u for u in card.kids('ul') if 'issues' in u.classes])
        self.assertEqual([c.kids('header')[0].kids('h2')[0].all_text() for c in seats],
                         [f'Selected {i+1}' for i in range(8)])

    def test_phone_only_additions_are_marked_and_collapsed_by_default_for_crews(self):
        body = self.build().read_text()
        tree = Tree(body)
        self.assertIn('.phone-only,.rower-sub,.rower-tap,.rower-toggle,.cv-toggle,.cv-more{display:none}', body)
        self.assertIn('phone-only', tree.find('section', aria_label='Crew at a glance')[0].classes)
        self.assertIn('phone-only', tree.find('section', cls='note')[0].classes)
        self.assertEqual(len([n for n in tree.find('li') if n.parent and 'glance-list' in n.parent.classes]), 8)
        toggles = tree.find('input', cls='rower-toggle')
        self.assertEqual(len(toggles), 8)
        self.assertFalse(any('checked' in t.attrs for t in toggles))

    def test_single_rower_card_starts_open(self):
        tree = Tree(self.build(n=1).read_text())
        self.assertIn('checked', tree.find('input', cls='rower-toggle')[0].attrs)
        self.assertFalse(tree.find(cls='glance'))

    def test_charts_are_the_original_images_with_no_extra_variants(self):
        tree = Tree(self.build().read_text())
        self.assertFalse(tree.find('picture') or tree.find('source'))
        srcs = [n.attrs['src'] for n in tree.find('img') if n.attrs.get('src', '').startswith('data:image/png')]
        self.assertEqual(sorted(srcs), sorted(['data:image/png;base64,SEQ', 'data:image/png;base64,TRUNK'] * 8
                                              + ['data:image/png;base64,SYNC']))

    def test_validation_block_keeps_every_line_and_hides_its_phone_toggle(self):
        out = self.build()
        before = out.read_text()
        metrics = {'sync': {'crew_selection': {'frames_with_group': 9, 'excluded_detections': 2}},
                   'rowers': [{'seat': 'Selected 1', 'summary': {'n_strokes': 6, 'tracking': {'observed_frames': 9}}}]}
        dominant.decorate_report(out, metrics, {'sampled_frames': 10})
        after = out.read_text()
        section = Tree(after).find('section', cls='crew-validation')[0]
        text = re.sub(r'\s+', ' ', section.all_text())
        self.assertIn('This does not validate the truth of every prediction.', text)
        self.assertIn('IDs indicate model tracks', text)
        self.assertEqual([n.attrs.get('style') for n in section.walk() if n.tag == 'input'], ['display:none'])
        self.assertEqual([n.attrs.get('style') for n in section.walk() if 'cv-more' in n.classes], ['display:none'])
        self.assertEqual(len([n for n in section.walk() if 'cv-detail' in n.classes]), 3)
        self.assertIn(before.split('<body>', 1)[1], after)


if __name__ == '__main__':
    unittest.main()
