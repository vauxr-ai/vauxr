import type { ReactNode } from "react";
interface Props {
  sidebar: ReactNode;
  main: ReactNode;
  talk: ReactNode;
  expanded?: boolean;
  log?: ReactNode;
}
/** Management and the stable voice owner occupy separate desktop space. */
export default function Layout({ sidebar, main, talk, expanded, log }: Props) {
  return (
    <div className={`app-shell ${expanded ? "companion-expanded" : ""}`}>
      {sidebar}
      <div className="workspace">
        <main id="management" className="management">{main}</main>
        {log}
      </div>
      {talk}
    </div>
  );
}
