import unittest
from auto_parts_api import photo_paths, has_photo, public_item

class TestPhotos(unittest.TestCase):
    a='/api/image/'+'a'*64
    b='/api/image/'+'b'*64
    def test_legacy(self):
        self.assertEqual(photo_paths({'photo':self.a}),[self.a])
    def test_gallery(self):
        item={'photo':self.a,'photos':[self.a,self.b]}
        self.assertEqual(photo_paths(item),[self.a,self.b])
        self.assertTrue(has_photo(item,self.b))
        self.assertEqual(public_item(item)['photos'],[self.a,self.b])
    def test_reject(self):
        for p in [[],[self.a]*2,[self.b,self.a],['https://example.com/a'],[self.a,3],self.a,[self.a]*7]:
            with self.subTest(p=p), self.assertRaises(ValueError):
                photo_paths({'photo':self.a,'photos':p})

if __name__=='__main__':
    unittest.main()
