# Rules for the measurement of #185, fixed before any result was read

Servers: `base` (master), `same` (the same file again, A/A), `gather` (one call for each unit), `nodelay` (`gather` with `TCP_NODELAY`). Units: an event of one 32-byte line, chunks of 1 KiB and 64 KiB. Three hosts, all reported. Server and client have two CPUs each. CPU: 12 rounds in balanced order, paired by round. Delay: 3 rounds of 100 units 5 ms apart and 30 units 50 ms apart, clients with default, immediate and delayed acknowledgements.

1. **The 40 ms wait** is confirmed for a client mode if `base` has a median delay of at least 20 ms in a cell of that mode on every host, and ruled out for a mode if P99 stays below 5 ms in all its cells on every host.
2. **`gather` is kept** if all of these hold on every host:
   - one call that sends and none that sets a timeout for each unit, with a fast reader;
   - the median paired change of server CPU per unit is a decrease larger than |A/A| for events and 1 KiB, with at least 10 of 12 rounds lower, and for 64 KiB it is no increase larger than max(|A/A|, 1 %);
   - the median delay of no cell is more than 0.1 ms above `base`;
   - the bytes on the wire are the same.
3. **`nodelay` is kept on top** if `gather` still has a cell with P95 of at least 5 ms that `nodelay` brings below 1 ms on every host, and its CPU per unit and units per second are not worse than those of `gather` by more than max(|A/A|, 1 %) for any unit. If only the second part fails, it is a trade-off: report both sides and leave the choice to the owner.
4. Ordinary responses: the hot-path budget passes, and the plain keep-alive cell of the repository's stream comparison shows no loss beyond its A/A.
