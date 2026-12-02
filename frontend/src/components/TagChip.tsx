export default function TagChip({ name, title, on, onRemove, onClick }: {
  name: string; title?: string; on?: boolean; onRemove?: () => void; onClick?: () => void;
}) {
  const cls = `chip${on ? ' chip-on' : ''}${onClick ? ' chip-link' : ''}`;
  // a clickable chip must be a real button so it is reachable and operable by keyboard
  if (onClick) {
    return (
      <button type="button" className={cls} title={title} aria-pressed={!!on} onClick={onClick}>
        {name}
      </button>
    );
  }
  return (
    <span className={cls} title={title}>
      {name}
      {onRemove && (
        <button className="chip-x" title="remove tag" onClick={onRemove}>
          ×
        </button>
      )}
    </span>
  );
}
