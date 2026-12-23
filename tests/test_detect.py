import threading
import unittest

from cam_bridge.drivers import Detector, by_name
from cam_bridge.drivers.base import CamError, Driver, Unreachable


def stub(name, answer):
    """A Driver subclass whose probe returns `answer` (or raises it) and counts calls."""
    class Stub(Driver):
        vendor = name
        calls = 0

        @classmethod
        def probe(cls, base, timeout):
            cls.calls += 1
            if isinstance(answer, BaseException):
                raise answer
            return answer
    Stub.__name__ = name
    return Stub


class DetectTest(unittest.TestCase):
    def test_detect_returns_first_matching_driver_in_order(self):
        a, b, c = stub('a', False), stub('b', True), stub('c', True)
        self.assertIs(Detector([a, b, c]).detect('http://h'), b)
        self.assertEqual(c.calls, 0)

    def test_detect_caches_per_base(self):
        a, b = stub('a', False), stub('b', True)
        d = Detector([a, b])
        d.detect('http://h')
        d.detect('http://h')
        self.assertEqual((a.calls, b.calls), (1, 1))

    def test_detect_miss_raises_and_is_not_cached(self):
        a = stub('a', False)
        d = Detector([a])
        with self.assertRaisesRegex(CamError, 'unknown camera type'):
            d.detect('http://h')
        with self.assertRaises(CamError):
            d.detect('http://h')
        self.assertEqual(a.calls, 2)

    def test_forget_drops_cache(self):
        b = stub('b', True)
        d = Detector([b])
        d.detect('http://h')
        d.forget('http://h')
        d.detect('http://h')
        self.assertEqual(b.calls, 2)

    def test_probe_exception_counts_as_no_match(self):
        a, b = stub('a', OSError('boom')), stub('b', True)
        self.assertIs(Detector([a, b]).detect('http://h'), b)

    def test_unreachable_reported_when_nothing_matches(self):
        a, b = stub('a', Unreachable('camera not reachable: refused')), stub('b', False)
        d = Detector([a, b])
        with self.assertRaisesRegex(CamError, 'not reachable: refused'):
            d.detect('http://h')
        with self.assertRaises(CamError):
            d.detect('http://h')
        self.assertEqual(a.calls, 2)  # not cached

    def test_unreachable_then_match_wins(self):
        a, b = stub('a', Unreachable('x')), stub('b', True)
        self.assertIs(Detector([a, b]).detect('http://h'), b)

    def test_by_name_unknown_raises_keyerror(self):
        with self.assertRaises(KeyError):
            by_name('acme', [stub('a', True)])
        self.assertEqual(by_name('a', [stub('a', True)]).vendor, 'a')

    def test_detect_parallel_same_base(self):
        a, b = stub('a', False), stub('b', True)
        d = Detector([a, b])
        results, errors = [], []

        def run():
            try:
                results.append(d.detect('http://h'))
            except Exception as e:  # noqa: BLE001 - collected for the assertion
                errors.append(e)
        threads = [threading.Thread(target=run) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(results, [b] * 20)


if __name__ == '__main__':
    unittest.main()
