# MBTA boarding departure observations
<!-- authority: agent -->

Build the C decision library with the published Mizume v0.10.0 compiler, then publish a JSON observation of scheduled boarding departures from the approved MBTA timetable and a complete TripUpdates snapshot. The decision and its retained cases are constructed through the Mizume edit API. Python handles the standard ZIP, CSV, time zone, and Protobuf formats, version checks, and publication.

The query selects a fixed service day, one to sixteen stops, and a window of scheduled departure times. The output distinguishes trip cancellation, skipped stop, no trip update, no stop update, explicit NO_DATA, stop reassignment, and departure events. It keeps the supplied uncertainty. It treats a directly specified delay of zero as a value. An absolute departure time takes precedence over a directly specified delay. The observation covers ordinary boarding on trips already in the schedule. It omits added and frequency-based trips, delay propagation between stops, estimates from arrival times, and passenger display policy. [GTFS Realtime fields](https://gtfs.org/documentation/realtime/reference/) · [MBTA's interpretation of uncertainty](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-realtime.md#uncertainty-values)

Supply the SHA-256 of each input. Both are copied and checked before parsing on closed private snapshots. The tool compares the realtime schedule version if the provider supplies one and checks the scheduled identity and start time of each relevant trip. Publication requires the previous report to use the same schedule and query. An identical replay preserves the inode. An older or conflicting same-time snapshot is rejected. Publishers using the same tool and stable parent directory share a lock, inspect the previous report while holding it, and replace the file atomically. The caller selects a trusted locally built library. [Published compiler](https://github.com/rvo-jp/Mizume/releases/tag/v0.10.0)

From the repository root use Python 3.13 with `gtfs-realtime-bindings==3.0.0` and `protobuf==7.36.2`. The two scratch directories must be new. On Linux the library file ends in `.so`.

```sh
python3 -m benchmarks.files.gtfs_realtime_board.core "$mizume" "$core"
python3 -m benchmarks.files.gtfs_realtime_board.prove "$core/libgtfs_departure.dylib" "$scratch"
```

The checker creates deterministic synthetic inputs and compares successful reports with a separate SQLite derivation from the original tables and updates. It checks old open readers, a stale replay, two concurrent publishers, malformed files, wrong identities, and stop mismatches. To repeat the real-input check, append `--live-inputs "$samples"` and supply the exact approved files named in `prove.py`. The MBTA endpoint yields a new snapshot over time. The exact 13-second pair came from an earlier capture and is not included here. [MBTA data endpoints](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-realtime.md#standard-feeds)

To use another approved pair, supply the day and the three Unix times explicitly. The search window is `[start, end)`. The observation time must be at most five minutes after the feed timestamp.

```sh
python3 -m benchmarks.files.gtfs_realtime_board.board \
    --library "$core/libgtfs_departure.dylib" \
    --schedule "$schedule" --schedule-sha256 "$schedule_sha256" \
    --updates "$updates" --updates-sha256 "$updates_sha256" \
    --day "$day" --as-of "$observed" --start "$start" --end "$end" \
    --stop "$stop" --output "$output"
```
