/** Ambient motion stays on the compositor and follows reduced-motion preferences. */
export default function StarField() {
  return (
    <div className="ambient-field" aria-hidden="true">
      <span className="ambient-glow ambient-glow-one" />
      <span className="ambient-glow ambient-glow-two" />
      <span className="ambient-grid" />
    </div>
  );
}
