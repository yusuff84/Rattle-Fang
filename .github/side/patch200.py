"""Add a test that counts connections whose end comes late although nothing is left to do, and change how the pool closes a connection.

Arguments: the folder of the sources and `none` or `remove`.
"""
import sys
from pathlib import Path

folder, change = Path(sys.argv[1]), sys.argv[2]
tests = folder / 'src/pool/extra_tests.rt'
text = tests.read_text()
is_on_demand = 'fn on_demand(pool: &mut Pool' in text
text += '''
#[test]
fn clients_see_the_end_at_once_while_another_worker_waits() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let timeout = Duration::from_secs(60);
    let config = ServerConfig { idle_timeout: timeout, read_timeout: timeout, write_timeout: timeout,
        ..ServerConfig::default() };
    let stop = AtomicBool::new(false);
    let routes: [crate::Route; 0] = [];
    let middleware: [crate::Middleware; 0] = [];
    let expected = b"HTTP/1.1 404 Not Found\\r\\nConnection: close\\r\\nContent-Length: 10\\r\\n\\r\\nNot Found\\n";
    let mut report = String::new();
    for calls_on_demand in [false, true] {
        PREPARE
        let mut late = 0u32;
        let mut complete = 0u32;
        let mut ended = 0u32;
        let mut rounds = 0u32;
        thread::scope(|scope| {
            for _ in 0..2 { scope.spawn(|| pool.work(0)); }
            let start = Instant::now();
            while start.elapsed() < Duration::from_secs(25) {
                let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
                client.set_read_timeout(Some(Duration::from_millis(200))).unwrap();
                client.write_all(b"GET / HTTP/1.1\\r\\nHo").unwrap();
                let (stream, _) = listener.accept().unwrap();
                pool.admit(stream, None, Instant::now());
                while pool.slots.iter().any(|slot| slot.lock().unwrap().parked.is_some()) { thread::yield_now(); }
                // By then one worker waits for the rest of the request and the other one for reports.
                let begin = Instant::now();
                while begin.elapsed() < Duration::from_micros(50) {}
                client.write_all(b"st:x\\r\\nConnection: close\\r\\n\\r\\n").unwrap();
                let mut wire = Vec::new();
                rounds += 1;
                if client.read_to_end(&mut wire).is_ok() {
                    assert_eq!(wire.as_slice(), &expected[..]);
                    continue;
                }
                late += 1;
                if wire.as_slice() == &expected[..] { complete += 1; }
                // This connection has nothing to do with the other one, but a worker comes back for it.
                let other = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
                let (stream, _) = listener.accept().unwrap();
                pool.admit(stream, None, Instant::now());
                drop(other);
                if client.read_to_end(&mut wire).is_ok() && wire.as_slice() == &expected[..] { ended += 1; }
            }
            pool.close();
        });
        let mode = if calls_on_demand { "on demand" } else { "in advance" };
        report.push_str(format!("{}: {} connections, {} without an end within 200 ms, {} of them with the whole response, {} ended with the next connection; ",
            mode, rounds, late, complete, ended).as_str());
    }
    panic!("{}", report);
}
'''.replace('PREPARE', '''let mut pool = Pool::new(2, Service::Exact(&routes, &middleware), &config, &stop, 2).unwrap();
        if calls_on_demand { on_demand(&mut pool); }''' if is_on_demand else '''if calls_on_demand { continue; }
        let pool = Pool::new(2, Service::Exact(&routes, &middleware), &config, &stop, 2).unwrap();''')
tests.write_text(text)

if change == 'remove':
    path = folder / 'src/pool.rt'
    text = path.read_text()
    old = '''        let pending = if deferred { connection.deferred.take() } else { None };
        drop(connection);
'''
    new = '''        let pending = if deferred { connection.deferred.take() } else { None };
        // A worker that waits for reports may be looking at this socket. Then the kernel would close it only when that
        // worker has its next report. Once the registration is gone, nobody looks at it any more.
        if connection.registered { let _ = self.readiness.remove(connection.stream.as_raw_fd()); }
        drop(connection);
'''
    assert text.count(old) == 1, text.count(old)
    path.write_text(text.replace(old, new))
