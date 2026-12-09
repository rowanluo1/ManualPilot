from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import pymupdf

from manualpilot.quote_locator import locate


class QuoteLocatorTests(unittest.TestCase):
    def make(self,rotation=0):
        pdf=pymupdf.open();page=pdf.new_page()
        page.insert_text((50,70),'Trip level is between 4 A and 8 A.\nThe CPU receives no report.',fontsize=12)
        page.insert_text((50,170),'The CPU receives no report.',fontsize=12)
        page.set_rotation(rotation)
        return pdf,page

    def test_unique_quote_preserves_source_and_returns_page_rectangles(self):
        pdf,page=self.make()
        try:
            text=page.get_text('text',sort=True)
            result=locate(page,text,'between 4 A and 8 A.')
            self.assertEqual(result['status'],'located',result)
            self.assertEqual(result['raw_quote'],'between 4 A and 8 A.')
            self.assertFalse(result['semantic_support_verified'])
            self.assertEqual(page.get_text('text',sort=True),text)
            self.assertEqual(len(result['rectangles']),1)
        finally:pdf.close()

    def test_duplicate_quote_requires_offsets_and_selects_second_occurrence(self):
        pdf,page=self.make()
        try:
            text=page.get_text('text',sort=True);quote='The CPU receives no report.'
            self.assertEqual(locate(page,text,quote)['reason'],'ambiguous_quote_requires_source_span')
            first=text.index(quote);second=text.index(quote,first+1)
            a=locate(page,text,quote,first,first+len(quote))
            b=locate(page,text,quote,second,second+len(quote))
            self.assertEqual(a['status'],'located');self.assertEqual(b['status'],'located')
            self.assertGreater(b['rectangles'][0][1],a['rectangles'][0][1])
        finally:pdf.close()

    def test_rotated_page_rectangles_stay_within_rendered_page(self):
        for rotation in (90,180,270):
            pdf,page=self.make(rotation)
            try:
                result=locate(page,page.get_text('text',sort=True),'between 4 A and 8 A.')
                self.assertEqual(result['status'],'located',result)
                for x0,y0,x1,y1 in result['rectangles']:
                    self.assertTrue(0<=x0<x1<=page.rect.width)
                    self.assertTrue(0<=y0<y1<=page.rect.height)
            finally:pdf.close()

    def test_source_drift_missing_quote_and_wrong_offsets_do_not_highlight(self):
        pdf,page=self.make()
        try:
            text=page.get_text('text',sort=True)
            for result in (locate(page,text+'changed','4 A'),locate(page,text,'999 A'),locate(page,text,'4 A',0,3)):
                self.assertEqual(result['status'],'unavailable')
                self.assertEqual(result['rectangles'],[])
        finally:pdf.close()

    def test_unverified_layout_order_is_explicitly_rejected(self):
        def text(option,**kwargs):
            if option=='text':return 'one two'
            return {'blocks':[{'lines':[{'spans':[{'chars':[{'c':'other','bbox':(0,0,10,10)}]}]}]}]}
        page=SimpleNamespace(rect=pymupdf.Rect(0,0,100,100),get_text=text)
        result=locate(page,'one two','one')
        self.assertEqual(result['reason'],'layout_character_order_not_verified')


if __name__=='__main__':unittest.main()
