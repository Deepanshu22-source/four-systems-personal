"""Offline tests for H01 PDF page boundaries and generated card page citations."""
import shutil, tempfile, unittest
from pathlib import Path
import contracts, engine


def build_minimal_pdf(page_texts):
    """Create a valid multi-page searchable PDF using standard Helvetica Type1 font."""
    objects = []
    # Object 1: Catalog, Object 2: Pages, Object 3: Font
    page_obj_ids = []
    next_id = 4
    page_entries = []
    for text in page_texts:
        p_id = next_id
        c_id = next_id + 1
        next_id += 2
        page_obj_ids.append(p_id)
        safe = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
        stream = f'BT /F1 12 Tf 50 720 Td ({safe}) Tj ET'.encode('latin-1') if safe else b''
        page_entries.append((p_id, c_id, stream))

    kids = ' '.join(f'{pid} 0 R' for pid in page_obj_ids)
    objects.append((1, b'<< /Type /Catalog /Pages 2 0 R >>'))
    objects.append((2, f'<< /Type /Pages /Kids [{kids}] /Count {len(page_obj_ids)} >>'.encode('ascii')))
    objects.append((3, b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'))
    for p_id, c_id, stream in page_entries:
        p_dict = (
            f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] '
            f'/Resources << /Font << /F1 3 0 R >> >> /Contents {c_id} 0 R >>'
        ).encode('ascii')
        c_dict = f'<< /Length {len(stream)} >>\nstream\n'.encode('ascii') + stream + b'\nendstream'
        objects.append((p_id, p_dict))
        objects.append((c_id, c_dict))

    out = bytearray(b'%PDF-1.4\n')
    offsets = {}
    for oid, body in objects:
        offsets[oid] = len(out)
        out.extend(f'{oid} 0 obj\n'.encode('ascii') + body + b'\nendobj\n')
    xref_pos = len(out)
    total = len(objects) + 1
    out.extend(f'xref\n0 {total}\n0000000000 65535 f \n'.encode('ascii'))
    for oid in range(1, total):
        out.extend(f'{offsets[oid]:010d} 00000 n \n'.encode('ascii'))
    out.extend(f'trailer\n<< /Size {total} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii'))
    return bytes(out)


class PdfPageCitationTests(unittest.TestCase):
    def test_format_pdf_pages_preserves_real_page_numbers_across_blank_pages(self):
        # Page 2 is a diagram-only blank text page, so Page 3 must still be labelled [Page 3]
        raw = 'Superkeys identify tuples.\f   \fCandidate keys are minimal superkeys.\f'
        formatted = contracts.format_pdf_pages(raw)
        self.assertIn('[Page 1]\nSuperkeys identify tuples.', formatted)
        self.assertNotIn('[Page 2]', formatted)
        self.assertIn('[Page 3]\nCandidate keys are minimal superkeys.', formatted)

    def test_validate_attaches_and_verifies_page_citations_and_rejects_wrong_page(self):
        source = (
            '[Page 1]\nA superkey uniquely identifies each tuple in a relation.\n\n'
            '[Page 2]\nA candidate key is a minimal superkey without redundant attributes.\n\n'
            '[Page 4]\nA primary key is the candidate key chosen by the designer.'
        )
        draft = dict(
            title='DBMS Keys PDF',
            summary='Keys across lecture slides.',
            cards=[
                dict(question='Q1?', answer='A1', quote='A superkey uniquely identifies each tuple', page='Page 1'),
                dict(question='Q2?', answer='A2', quote='A candidate key is a minimal superkey'),
                dict(question='Q3?', answer='A3', quote='candidate key chosen by the designer', page='4'),
            ],
        )
        validated = contracts.validate('study', draft, source)
        self.assertEqual([c['page'] for c in validated['cards']], ['Page 1', 'Page 2', 'Page 4'])

        # Claiming Page 1 for a quote that only appears on Page 4 must be rejected
        bad = dict(
            title='DBMS Keys PDF',
            summary='Keys across lecture slides.',
            cards=[
                dict(question='Q1?', answer='A1', quote='A superkey uniquely identifies each tuple', page='Page 1'),
                dict(question='Q2?', answer='A2', quote='A candidate key is a minimal superkey', page='Page 2'),
                dict(question='Q3?', answer='A3', quote='candidate key chosen by the designer', page='Page 1'),
            ],
        )
        with self.assertRaises(ValueError):
            contracts.validate('study', bad, source)

    @unittest.skipUnless(shutil.which('pdftotext'), 'Poppler pdftotext required')
    def test_read_source_extracts_real_multipage_pdf_with_page_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / 'lecture.pdf'
            pdf_path.write_bytes(build_minimal_pdf([
                'B+ tree internal nodes guide search.',
                '',
                'Leaf nodes store sorted data pointers.',
            ]))
            extracted = engine.read_source(pdf_path)
            self.assertIn('[Page 1]\nB+ tree internal nodes guide search.', extracted)
            self.assertIn('[Page 3]\nLeaf nodes store sorted data pointers.', extracted)
