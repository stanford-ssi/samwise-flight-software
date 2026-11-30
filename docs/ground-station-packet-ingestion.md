# SAMWISE packet ingestion handoff

The collector and dashboard are ready for draft review. Keep TinyGS disabled
until its webhook body and authentication match the receiver. A mismatch can
reject live deliveries. [Issue #356](https://github.com/stanford-ssi/samwise-flight-software/issues/356)

## Implemented

- Authenticated TinyGS, Merry, and Pippin intake through one collector. The
  collector stores original packet bytes, source, station, and receive time in
  SQLite before acknowledging delivery. Retries reuse the same receipt, and
  separate station receptions stay distinct.
- Beacon decoding for both fixture-backed layouts. The log also retains raw
  frames with an unknown format or failed validation. The dashboard shows
  live packets, provenance, raw hex, and paginated history, with HTTP fallback
  if the WebSocket is unavailable.
- A hardware-free collector, local fixture replay, and a single-capture Pi
  uploader. Storage runs off the radio command thread. [Ground station setup](../ground_station/README.md#packet-collector-and-dashboard)

## Verified locally

- **100 tests passed.** Repeated tests covered concurrent retries, WebSocket
  delivery, and shutdown. Firefox exercised the running collector with
  fixture and simulated deliveries. Local HTTPS checks covered certificate
  validation and Pi upload retries. Changed-file lint passed.
- An archived TinyGS REST packet replay preserved all 80 raw bytes, its ID,
  and timestamp. This covers historical packet fields. The replay used local
  credentials, and the current webhook body and auth remain provisional. [Archived packet](https://github.com/tinygs/tinyGS/issues/259#issuecomment-2726035473)

## Remaining work

1. **TinyGS.** Confirm onboarding and mission ID. Verify the radio settings and
   Kaitai decoder against a bench capture. Replay a redacted provider request to
   check the body, authentication scheme, encoding, timestamps, and IDs. Trace
   a provider delivery through staging HTTPS, storage, and the dashboard, and
   verify retries. [TinyGS integration guide](https://tinygs.com/tutorials/how-to-add-new-satellite/#4-real-time-data-forwarding-webhooks)
2. **Merry and Pippin.** Connect each Pi's receive process to continuous upload.
   Bench-test both radios before launch. Check exact bytes, source and station
   labels, and recovery after a connection loss or retry.
3. **Deployment.** Choose the production store and host. For SQLite, configure
   durable storage, backups, and retention. Expose only `POST /ingest/tinygs`
   through the public HTTPS proxy. Check restart, restore, and delivery failure reporting.
4. **CI.** Replace the inherited Python 3.8 and `[test]` setup with Python 3.11
   and the locked dev dependencies. Account for the existing repository-wide
   lint failures and confirm PR checks. [Ground station workflow](../.github/workflows/ground-station-tests.yml)
