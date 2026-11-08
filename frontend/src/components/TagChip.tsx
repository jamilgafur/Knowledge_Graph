export default function TagChip({ name, title, onRemove, onClick }: {
  name: string; title?: string; onRemove?: () => void; onClick?: () => void;
}) {
  return (
    <span className={`chip${onClick ? ' chip-link' : ''}`} title={title} onClick={onClick}>
      {name}
      {onRemove && (
        <button className="chip-x" title="remove tag" onClick={(e) => { e.stopPropagation(); onRemove(); }}>
          ×
        </button>
      )}
    </span>
  );
}
