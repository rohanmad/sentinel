export default function AboutPage() {
  return (
    <div className="page prose">
      <h1>How Sentinel works</h1>
      <p>
        Aircraft broadcast their position over ADS-B along with how much they trust it: the Navigation Integrity Category
        (NIC) and Navigation Accuracy Category (NACp). When GPS is jammed, receivers lose satellites and these values drop.
        Sentinel ingests live data from community receiver networks, finds areas where many aircraft report degraded
        navigation at once, and tracks each as an event with a start, a changing footprint, and an end.
      </p>

      <h2>Detection</h2>
      <ol>
        <li><b>Only trustworthy witnesses vote.</b> Positions computed on the ground (MLAT, TIS-B) always report NIC 0, so
          they are ignored unless the feed marks GPS as lost. An aircraft counts only after it has reported good integrity
          earlier in the same flight, which excludes old or faulty avionics.</li>
        <li><b>Onset, not recovery.</b> Degraded reports count for 20 minutes after GPS degrades, so the slow recovery after
          leaving a jammed area does not paint distant cells.</li>
        <li><b>One aircraft, one vote per cell.</b> Positions are binned into H3 hexagons (~1,800 km²) over a 30-minute
          sliding window. A cell's share uses gpsjam's sparse-safe formula, 100 × (bad − 1) / total, and needs at least 3 aircraft.</li>
        <li><b>Events with hysteresis.</b> Cells above 10% open an event; an event keeps cells above 5%. Neighboring cells
          merge into one event, new events must persist for two consecutive updates, and events close after 10 quiet minutes.</li>
        <li><b>Spoofing is separate.</b> A spoofed receiver can report a confident, wrong position. Sentinel flags physically
          impossible jumps (over 1,200 knots), credits them to the aircraft's real position, and opens spoofing events when
          multiple aircraft jump in the same area.</li>
      </ol>

      <h2>Accuracy</h2>
      <p>
        The same detection code runs in production and in a backtest harness that replays traffic on a simulated clock and
        scores detected events against known interference. On 20 synthetic scenarios (80 simulated hours, 1.9M positions)
        it found all 37 emitters with no false alarms and a median delay under a minute. Synthetic traffic checks the
        pipeline against a known answer, not real-world accuracy; for that, live detections are compared with publicly
        reported interference areas, and recorded data can be replayed through the same harness.
      </p>

      <h2>Limitations</h2>
      <ul>
        <li>Low integrity indicates <i>suspected</i> interference, not a confirmed jammer.</li>
        <li>No traffic means no data. Empty areas are unknown, not clean.</li>
        <li>The map shows where aircraft were affected, not where an emitter is.</li>
      </ul>

      <h2>Data</h2>
      <p>
        Aircraft data from <a href="https://adsb.fi">adsb.fi</a> and <a href="https://adsb.lol">adsb.lol</a> contributors
        (ODbL 1.0). Detection method builds on <a href="https://gpsjam.org/faq">GPSJAM</a> and published research on
        ADS-B-based GNSS interference monitoring.
      </p>
    </div>
  )
}
