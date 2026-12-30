import PairingMessages from "./PairingMessages";

export default function GeneralSettingsPanel() {
  return (
    <div className="auth-panel card space-y-4 p-5">
      <h2>General</h2>
      <section className="space-y-3" aria-label="Spoken pairing messages">
        <h3>Spoken pairing messages</h3>
        <p>
          Customize the welcome prompt and four-digit code announcement spoken
          by physical speakers when they enter pairing mode.
        </p>
        <PairingMessages />
      </section>
    </div>
  );
}
