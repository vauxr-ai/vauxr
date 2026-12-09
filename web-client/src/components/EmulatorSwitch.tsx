interface Props {
  label: string;
  checked: boolean;
  disabled?: boolean;
  pending?: boolean;
  onToggle: () => void;
}

export default function EmulatorSwitch({ label, checked, disabled, pending, onToggle }: Props) {
  return (
    <button type="button" role="switch" aria-label={label} aria-checked={checked}
      aria-description={pending ? "Starting; switch off to cancel" : undefined}
      className="emulator-switch focus-ring" disabled={disabled} onClick={onToggle}>
      <span>{label}</span>
      {/* The segments show both states of one native keyboard toggle, not two tab stops. */}
      <span className="segmented-control segmented-control--compact" aria-hidden="true">
        <span className="segmented-option" data-selected={!checked}>Off</span>
        <span className="segmented-option" data-selected={checked}>On</span>
      </span>
    </button>
  );
}
