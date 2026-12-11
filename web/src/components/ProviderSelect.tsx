import { useId, type Ref } from "react";
import type { ProviderStatus } from "../types";

export type ProvidersState =
  { kind: "loading" } | { kind: "error" } | { kind: "loaded"; providers: ProviderStatus[] };

interface Props {
  state: ProvidersState;
  selected: string | null;
  disabled: boolean;
  onChange: (providerId: string) => void;
  /** Lets the page move focus to the picker when a review needs a choice first. */
  selectRef?: Ref<HTMLSelectElement>;
}

export const PICK_ONLY_HINT = "Providers that use your API key are only used when you choose them.";

/**
 * Providers that use the person's own API key. Like the runner, the page never picks one for them:
 * it's used only when chosen. Mirrors pr_evidence_reviewer.llm.selection.EXPLICIT_ONLY_IDS.
 */
export const PICK_ONLY_PROVIDER_IDS: ReadonlySet<string> = new Set([
  "anthropic_api",
  "openai_api",
  "gemini_api",
]);

/** The first ready provider that may be picked automatically, as the runner does. */
export function defaultProvider(providers: ProviderStatus[]): string | null {
  return (
    providers.find((provider) => provider.available && !PICK_ONLY_PROVIDER_IDS.has(provider.id))
      ?.id ?? null
  );
}

export function ProviderSelect({ state, selected, disabled, onChange, selectRef }: Props) {
  const selectId = useId();
  const detailId = useId();
  const pickHintId = useId();
  const reasonsId = useId();

  if (state.kind === "loading") {
    return <p className="hint provider-field">Checking which model providers are ready…</p>;
  }
  if (state.kind === "error") {
    return (
      <p className="hint provider-field">
        Couldn&apos;t check which model providers are ready, so the first ready one will be used.
      </p>
    );
  }

  const { providers } = state;
  const chosen = providers.find((provider) => provider.id === selected);
  const notReady = providers.filter((provider) => !provider.available);
  const anyReady = providers.length > notReady.length;
  const needsChoice = !chosen && anyReady;
  const describedBy = [
    chosen ? detailId : null,
    needsChoice ? pickHintId : null,
    notReady.length > 0 ? reasonsId : null,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className="provider-field">
      <label htmlFor={selectId}>Model provider</label>
      <select
        id={selectId}
        ref={selectRef}
        value={selected ?? ""}
        disabled={disabled}
        aria-describedby={describedBy || undefined}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      >
        {!chosen && (
          <option value="" disabled>
            {anyReady ? "Choose a model provider" : "No model provider is ready"}
          </option>
        )}
        {providers.map((provider) => (
          <option key={provider.id} value={provider.id} disabled={!provider.available}>
            {provider.available ? provider.name : `${provider.name} (not ready)`}
          </option>
        ))}
      </select>
      {chosen && (
        <p id={detailId} className="hint">
          {chosen.detail}
        </p>
      )}
      {needsChoice && (
        <p id={pickHintId} className="hint">
          {PICK_ONLY_HINT}
        </p>
      )}
      {notReady.length > 0 && (
        <div id={reasonsId} className="provider-reasons">
          <p className="hint">Not ready:</p>
          <ul>
            {notReady.map((provider) => (
              <li key={provider.id}>
                <strong>{provider.name}:</strong> {provider.detail}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
