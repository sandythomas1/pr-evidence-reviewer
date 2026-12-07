import { useId, useState, type RefObject, type SubmitEvent } from "react";
import { prLinkProblem } from "../prUrl";

interface Props {
  busy: boolean;
  /** The link in the field. The page owns it, so "Review again" can fill it in. */
  value: string;
  onChange: (value: string) => void;
  onSubmit: (prUrl: string) => void;
  /** Lets the page move focus to the field. */
  inputRef?: RefObject<HTMLInputElement | null>;
}

export function PrLinkForm({ busy, value, onChange, onSubmit, inputRef }: Props) {
  const inputId = useId();
  const hintId = useId();
  const problemId = useId();
  // A problem describes the link it was found in, so it goes away once the field holds another.
  const [checked, setChecked] = useState<{ value: string; problem: string } | null>(null);
  const problem = checked !== null && checked.value === value ? checked.problem : null;

  function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const found = prLinkProblem(value);
    setChecked(found ? { value, problem: found } : null);
    if (!found) onSubmit(value.trim());
  }

  return (
    <form className="pr-form" onSubmit={handleSubmit} noValidate>
      <label htmlFor={inputId}>Pull request link</label>
      <p id={hintId} className="hint">
        A github.com pull request your gh sign-in can read. Nothing is posted to GitHub.
      </p>
      <div className="pr-form-row">
        <input
          id={inputId}
          ref={inputRef}
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder="https://github.com/owner/repo/pull/123"
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
          }}
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? `${hintId} ${problemId}` : hintId}
        />
        <button type="submit" disabled={busy}>
          {busy ? "Reviewing…" : "Review pull request"}
        </button>
      </div>
      {problem && (
        <p id={problemId} className="field-error">
          {problem}
        </p>
      )}
    </form>
  );
}
