"""Let the failing test tell which exchange has no end, and what the pool looks like then."""
import sys
from pathlib import Path

path = Path(sys.argv[1]) / 'src/pool/extra_tests.rt'
text = path.read_text()
old = '''            client.read_to_end(&mut wire).unwrap();
            assert!(wire.starts_with(b"HTTP/1.1 200 OK\\r\\n"), "{}", String::from_utf8_lossy(first));
'''
new = '''            if client.read_to_end(&mut wire).is_err() {
                let (watchers, resting, called) = {
                    let watch = pool.watch.lock().unwrap();
                    (watch.watchers, watch.resting, watch.called)
                };
                panic!("no end of {} size {} after {} bytes, watchers {} resting {} called {} parked {} {}",
                    String::from_utf8_lossy(first), size, wire.len(), watchers, resting, called, waits(pool, 0), waits(pool, 1));
            }
            assert!(wire.starts_with(b"HTTP/1.1 200 OK\\r\\n"), "{}", String::from_utf8_lossy(first));
'''
assert text.count(old) == 1, text.count(old)
path.write_text(text.replace(old, new))
