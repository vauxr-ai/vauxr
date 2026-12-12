import { forwardRef } from "react";

interface Props {
  label: string;
  onClick: () => void;
}

const CloseButton = forwardRef<HTMLButtonElement, Props>(function CloseButton({ label, onClick }, ref) {
  return <button ref={ref} type="button" className="icon-close focus-ring" aria-label={label} onClick={onClick}>
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor"
      strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
      <path d="M4.5 4.5l7 7m0-7-7 7" />
    </svg>
  </button>;
});

export default CloseButton;
