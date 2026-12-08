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
      <span className="emulator-switch-track" aria-hidden="true" />
      <span className="emulator-switch-state" aria-hidden="true">
        {pending ? "Starting" : checked ? "On" : "Off"}
      </span>
    </button>
  );
}
