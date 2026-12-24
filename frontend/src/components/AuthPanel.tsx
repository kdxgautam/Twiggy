import { useId, useState } from "react";
import { AlertCircle, Eye, EyeOff, Leaf } from "lucide-react";
import { api, AppApiError } from "../api/client";
import { CANONICAL_ALLERGENS, SUPPORTED_CITIES, type Diet } from "../types/api";

interface AuthPanelProps {
  onAuthenticated: (token: string) => void;
}

const DIET_OPTIONS: Array<{ value: Diet; label: string }> = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-vegetarian" },
];

export function AuthPanel({ onAuthenticated }: AuthPanelProps) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [diet, setDiet] = useState<Diet>("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [city, setCity] = useState<string>("Bengaluru");
  const [budget, setBudget] = useState<string>("500");
  const [addressLine, setAddressLine] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const headingId = useId();
  const emailId = useId();
  const passwordId = useId();
  const pwdHintId = useId();
  const cityId = useId();
  const budgetId = useId();
  const addressId = useId();

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item],
    );
  }

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    if (!email.trim() || !password) {
      setError("Please enter both your email address and password.");
      return;
    }
    if (mode === "signup" && password.length < 8) {
      setError("Password must be at least 8 characters long.");
      return;
    }

    setPending(true);
    try {
      if (mode === "login") {
        const res = await api.login({ email: email.trim(), password });
        onAuthenticated(res.token);
      } else {
        const parsedBudget = budget.trim() ? Number.parseInt(budget, 10) : null;
        const res = await api.signup({
          email: email.trim(),
          password,
          diet,
          allergens,
          city,
          default_budget_inr:
            parsedBudget && Number.isFinite(parsedBudget) && parsedBudget > 0
              ? parsedBudget
              : null,
          address_line: addressLine.trim() || null,
        });
        onAuthenticated(res.token);
      }
    } catch (err) {
      if (err instanceof AppApiError) {
        setError(err.message);
      } else {
        setError("Could not reach the Twiggy Genie server. Please try again.");
      }
    } finally {
      setPending(false);
    }
  }

  return (
    <main className="auth-page" id="main-content">
      <div className="auth-card">
        <div className="auth-header">
          <div className="brand-mark">
            <Leaf aria-hidden="true" size={22} />
            <span>Twiggy Genie</span>
          </div>
          <h1 id={headingId} tabIndex={-1}>
            {mode === "login" ? "Sign in to your account" : "Create your ordering profile"}
          </h1>
          <p className="hint">
            Policy-constrained food ordering assistant. Simulated orders only — no real
            payments or deliveries.
          </p>
        </div>

        <div className="auth-tabs" role="tablist" aria-label="Authentication mode">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "login"}
            className={`btn ${mode === "login" ? "btn-primary" : ""}`}
            onClick={() => {
              setMode("login");
              setError(null);
            }}
          >
            Sign in
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "signup"}
            className={`btn ${mode === "signup" ? "btn-primary" : ""}`}
            onClick={() => {
              setMode("signup");
              setError(null);
            }}
          >
            Sign up
          </button>
        </div>

        {error && (
          <div className="banner banner-error" role="alert" style={{ marginBlockEnd: "1rem" }}>
            <AlertCircle aria-hidden="true" size={18} style={{ flexShrink: 0 }} />
            <span>{error}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} aria-labelledby={headingId} method="post" noValidate>
          <div className="field">
            <label htmlFor={emailId}>
              Email address <span aria-hidden="true">*</span>
            </label>
            <input
              id={emailId}
              name="email"
              type="email"
              required
              autoComplete="username"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                if (error) setError(null);
              }}
              aria-invalid={error && !email.trim() ? true : undefined}
            />
          </div>

          <div className="field">
            <label htmlFor={passwordId}>
              Password <span aria-hidden="true">*</span>
            </label>
            <span id={pwdHintId} className="hint">
              {mode === "signup" ? "Use at least 8 characters." : "Enter your account password."}
            </span>
            <div className="password-row">
              <input
                id={passwordId}
                name="password"
                type={showPassword ? "text" : "password"}
                required
                minLength={mode === "signup" ? 8 : undefined}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                aria-describedby={pwdHintId}
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  if (error) setError(null);
                }}
              />
              <button
                type="button"
                className="btn btn-icon"
                aria-pressed={showPassword}
                aria-label={showPassword ? "Hide password" : "Show password"}
                onClick={() => setShowPassword((v) => !v)}
              >
                {showPassword ? <EyeOff aria-hidden="true" size={18} /> : <Eye aria-hidden="true" size={18} />}
              </button>
            </div>
          </div>

          {mode === "signup" && (
            <>
              <fieldset>
                <legend>Dietary preference</legend>
                <div className="radio-row">
                  {DIET_OPTIONS.map((opt) => (
                    <label key={opt.value} className="inline-check">
                      <input
                        type="radio"
                        name="diet"
                        value={opt.value}
                        checked={diet === opt.value}
                        onChange={() => setDiet(opt.value)}
                      />
                      <span>{opt.label}</span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <fieldset>
                <legend>Allergens to strictly exclude</legend>
                <div className="checkbox-grid">
                  {CANONICAL_ALLERGENS.map((alg) => (
                    <label key={alg} className="inline-check">
                      <input
                        type="checkbox"
                        name="allergens"
                        value={alg}
                        checked={allergens.includes(alg)}
                        onChange={() => toggleAllergen(alg)}
                      />
                      <span>{alg.replace("_", " ")}</span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <div className="field">
                <label htmlFor={cityId}>City</label>
                <select
                  id={cityId}
                  name="city"
                  value={city}
                  onChange={(e) => setCity(e.target.value)}
                >
                  {SUPPORTED_CITIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </div>

              <div className="field">
                <label htmlFor={budgetId}>Default soft budget (INR, optional)</label>
                <input
                  id={budgetId}
                  name="default_budget_inr"
                  type="text"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  value={budget}
                  onChange={(e) => setBudget(e.target.value.replace(/[^0-9]/g, ""))}
                />
              </div>

              <div className="field">
                <label htmlFor={addressId}>Delivery address (optional)</label>
                <textarea
                  id={addressId}
                  name="address_line"
                  rows={2}
                  autoComplete="street-address"
                  value={addressLine}
                  onChange={(e) => setAddressLine(e.target.value)}
                />
              </div>
            </>
          )}

          <button type="submit" className="btn btn-primary" style={{ width: "100%" }} disabled={pending}>
            {pending
              ? mode === "login"
                ? "Signing in…"
                : "Creating account…"
              : mode === "login"
                ? "Sign in"
                : "Create account"}
          </button>
        </form>
      </div>
    </main>
  );
}
