import unittest

from auto_parts_api import public_item
from auto_parts_domain import review_car_offer, reviewed_car_offer
from auto_parts_website import _visible
from datetime import datetime, timezone


class CarOfferTest(unittest.TestCase):
    def test_owner_review_not_inferred_from_valuation_or_source(self):
        car = {'kind': 'car', 'status': 'available', 'market': 700, 'quick': 550,
               'description': 'SDK: OLDOWNER', 'sdk': 'OLDOWNER'}
        self.assertIsNone(reviewed_car_offer(car))
        self.assertFalse(_visible(car, datetime.now(timezone.utc)))
        self.assertNotIn('quick', public_item(car))
        self.assertNotIn('sdk', public_item(car))

    def test_projection_adds_only_reviewed_asking_price_and_sdk(self):
        car = {'kind': 'car', 'status': 'available', 'market': 900, 'quick': 550,
               **review_car_offer(700, ' testcode ')}
        self.assertTrue(_visible(car, datetime.now(timezone.utc)))
        self.assertEqual(public_item(car), {'kind': 'car', 'status': 'available',
                                            'asking_price': 700, 'sdk': 'TESTCODE'})
        self.assertEqual(public_item({**car, 'kind': 'part'}),
                         {'kind': 'part', 'status': 'available', 'quick': 550})

    def test_invalid_offer_values(self):
        for price, code in ((True, 'TESTCODE'), (0, 'TESTCODE'), (700.001, 'TESTCODE'),
                            (float('nan'), 'TESTCODE'), (700, 'ABC12345'), (700, '')):
            with self.subTest(price=price, code=code), self.assertRaises(ValueError):
                review_car_offer(price, code)
