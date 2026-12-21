from concurrent.futures import ThreadPoolExecutor

from lbx.disk_cache import DiskCache


def test_eviction_uses_bytes_and_recent_reads_across_restarts(tmp_path):
    path = tmp_path / "cache.sqlite3"
    cache = DiskCache(path, 10)
    cache.put("a", b"1234")
    cache.put("b", b"56789")
    assert cache.get("a") == b"1234"
    cache = DiskCache(path, 10)
    cache.put("c", b"012345")
    assert cache.get("b") is None
    assert cache.get("a") == b"1234"
    assert cache.get("c") == b"012345"
    cache.put("large", b"x" * 11)
    assert cache.get("large") is None
    assert cache.get("a") == b"1234"


def test_replacement_resizing_and_zero_budget(tmp_path):
    path = tmp_path / "cache.sqlite3"
    cache = DiskCache(path, 12)
    cache.put("a", b"123456789")
    cache.put("a", b"1")
    cache.put("b", b"56789")
    assert cache.get("a") == b"1"
    cache = DiskCache(path, 4)
    assert cache.get("b") is None
    assert cache.get("a") == b"1"
    cache = DiskCache(path, 0)
    cache.put("b", b"abc")
    assert cache.get("a") is cache.get("b") is None
    assert DiskCache(path, 4).get("a") is None


def test_concurrent_connections_share_one_limit_and_return_complete_files(tmp_path):
    path = tmp_path / "cache.sqlite3"
    caches = [DiskCache(path, 4000) for _ in range(2)]

    def access(index):
        cache = caches[index % 2]
        data = bytes([index]) * 1000
        cache.put(str(index), data)
        assert cache.get(str(index)) in (data, None)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(access, range(25)))
    assert sum(caches[0].get(str(i)) is not None for i in range(25)) == 4
