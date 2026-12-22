import json
from pathlib import Path

from PIL import Image

from scripts.dataset2_dry_run import build_manifest, classify_note


def fixture(tmp_path):
    (tmp_path / 'dataset_2/IMG').mkdir(parents=True)
    (tmp_path / 'dataset_2/XML').mkdir()
    (tmp_path / 'dataset_2/TXT').mkdir()
    Image.new('RGB', (100, 50)).save(tmp_path / 'dataset_2/IMG/a.jpg')
    (tmp_path / 'dataset_2/TXT/a.txt').write_text('0 .5 .5 .5 .5\n')
    (tmp_path / 'dataset_2/XML/a.xml').write_text('<annotation><filename>a.jpg</filename><size><width>100</width><height>50</height></size><object><name>pothole</name><bndbox><xmin>10</xmin><ymin>5</ymin><xmax>60</xmax><ymax>30</ymax></bndbox></object></annotation>')
    row = {'image': 'dataset_2/IMG/a.jpg', 'xml': 'dataset_2/XML/a.xml', 'yolo': 'dataset_2/TXT/a.txt'}
    return row


def test_exact_notes_only():
    assert classify_note('xml benar, yolo salah') == 'xml'
    assert classify_note('xml benar, yolo salah; tapi ada yg kelewat') == 'human'
    assert classify_note('yolo benar, xml salah') == 'human'


def test_valid_xml_candidate_and_review_snapshot(tmp_path):
    row = fixture(tmp_path)
    store = {'reviews': {'d2:a': {'decision': 'revise', 'notes': 'xml benar, yolo salah'}}}
    result = build_manifest(tmp_path, [row], store, 'abc', 'def')
    item = result['items'][0]
    assert item['category'] == 'corrected_candidate'
    assert item['candidate_yolo'] == ['0 0.35 0.35 0.5 0.5']
    assert item['review'] == store['reviews']['d2:a']
    assert len(item['sources']['image']['sha256']) == 64


def test_invalid_xml_is_not_candidate(tmp_path):
    row = fixture(tmp_path)
    xml = tmp_path / row['xml']
    xml.write_text(xml.read_text().replace('<xmax>60</xmax>', '<xmax>101</xmax>'))
    store = {'reviews': {'d2:a': {'decision': 'revise', 'notes': 'xml benar, yolo salah'}}}
    assert build_manifest(tmp_path, [row], store, '', '')['items'][0]['category'] == 'needs_human'


def test_pending_and_orphan_reviews_reported(tmp_path):
    row = fixture(tmp_path)
    store = {'reviews': {'d2:orphan': {'decision': 'approve'}}}
    result = build_manifest(tmp_path, [row], store, '', '')
    assert result['items'][0]['category'] == 'needs_human'
    assert result['orphan_review_ids'] == ['d2:orphan']
