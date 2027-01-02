import { localityLabel, type EndpointLocality } from "../locality";

export default function LocalityPill({
  locality,
  className = "",
}: {
  locality: EndpointLocality | null | undefined;
  className?: string;
}) {
  const label = localityLabel(locality);
  if (!label || !locality) return null;
  return (
    <span
      className={`pill locality-pill locality-pill-${locality}${className ? ` ${className}` : ""}`}
      data-locality={locality}
    >
      {label}
    </span>
  );
}
