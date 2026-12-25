import { useId, useState } from "react";
import {
  Activity,
  AlertCircle,
  Eye,
  EyeOff,
  Leaf,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, AppApiError, setStoredToken } from "../api/client";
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

function BrandShowcasePane() {
  return (
    <aside className="auth-brand-pane" aria-label="About Twiggy Genie">
      <div className="auth-brand-logo">
        <span className="auth-brand-icon">
          <Leaf aria-hidden="true" size={20} />
        </span>
        <span>Twiggy Genie</span>
      </div>

      <div>
        <h2 className="auth-hero-title">Order food safely with an AI concierge.</h2>
        <p className="auth-hero-sub">
          Natural-language ordering across 6 Indian cities with every diet, allergen, budget,
          and confirmation rule enforced deterministically on the server.
        </p>

        <ul className="auth-feature-list">
          <li className="auth-feature-item">
            <span className="auth-feature-badge">
              <ShieldCheck aria-hidden="true" size={16} />
            </span>
            <div>
              <strong>Hard policy guardrails in code</strong>
              <p style={{ opacity: 0.78, marginTop: "0.1rem" }}>
                Zero allergen leaks, strict diet matching, and two-stage approval above ₹2,000.
              </p>
            </div>
          </li>
          <li className="auth-feature-item">
            <span className="auth-feature-badge">
              <Sparkles aria-hidden="true" size={16} />
            </span>
            <div>
              <strong>Transparent MCP tool traces</strong>
              <p style={{ opacity: 0.78, marginTop: "0.1rem" }}>
                Watch Genie search, filter, and preview your cart live before you confirm.
              </p>
            </div>
          </li>
          <li className="auth-feature-item">
            <span className="auth-feature-badge">
              <Activity aria-hidden="true" size={16} />
            </span>
            <div>
              <strong>Live SSE tracking &amp; Hinglish voice</strong>
              <p style={{ opacity: 0.78, marginTop: "0.1rem" }}>
                Real-time order updates, mealtime picks, and optional LiveKit voice ordering.
              </p>
            </div>
          </li>
        </ul>
      </div>

      <p className="auth-brand-footer">
        Simulated ordering environment · No real payments or deliveries.
      </p>
    </aside>
  );
}

export function AuthPanel({ onAuthenticated }: AuthPanelProps) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [step, setStep] = useState<"credentials" | "profile">("credentials");
  const [pendingToken, setPendingToken] = useState<string | null>(null);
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

  async function handleCredentialsSubmit(e: React.FormEvent<HTMLFormElement>) {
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
        const res = await api.signup({ email: email.trim(), password });
        setStoredToken(res.token);
        setPendingToken(res.token);
        setError(null);
        setStep("profile");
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

  async function handleProfileSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!pendingToken) return;
    setError(null);
    setPending(true);
    try {
      const parsedBudget = budget.trim() ? Number.parseInt(budget, 10) : null;
      await api.updateProfile(
        {
          diet,
          allergens,
          city,
          default_budget_inr:
            parsedBudget && Number.isFinite(parsedBudget) && parsedBudget > 0
              ? parsedBudget
              : null,
          address_line: addressLine.trim() || null,
        },
        pendingToken,
      );
      onAuthenticated(pendingToken);
    } catch (err) {
      if (err instanceof AppApiError) {
        setError(err.message);
      } else {
        setError("Could not save your food profile. Please try again or skip for now.");
      }
    } finally {
      setPending(false);
    }
  }

  if (step === "profile" && pendingToken) {
    return (
      <div className="auth-split">
        <BrandShowcasePane />
        <main className="auth-form-pane" id="main-content">
          <div className="auth-card">
            <div className="auth-header">
              <div className="brand-mark">
                <span className="brand-icon-sm">
                  <Leaf aria-hidden="true" size={16} />
                </span>
                <span>Twiggy Genie</span>
              </div>
              <span className="badge badge-brand" style={{ alignSelf: "flex-start" }}>
                Step 2 of 2
              </span>
              <h1 id={headingId} tabIndex={-1} style={{ fontSize: "1.45rem" }}>
                Complete your food profile
              </h1>
              <p className="hint">
                Tell Genie your diet, allergens, and city so every search and order stays safe.
                You can update these anytime in Profile settings.
              </p>
            </div>

            {error && (
              <div className="banner banner-error" role="alert" style={{ marginBlockEnd: "1rem" }}>
                <AlertCircle aria-hidden="true" size={18} style={{ flexShrink: 0 }} />
                <span>{error}</span>
              </div>
            )}

            <form onSubmit={handleProfileSubmit} aria-labelledby={headingId} noValidate>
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

              <div className="field-grid-2">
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
                  <label htmlFor={budgetId}>Default budget (INR)</label>
                  <input
                    id={budgetId}
                    name="default_budget_inr"
                    type="text"
                    inputMode="numeric"
                    pattern="[0-9]*"
                    placeholder="500"
                    value={budget}
                    onChange={(e) => setBudget(e.target.value.replace(/[^0-9]/g, ""))}
                  />
                </div>
              </div>

              <div className="field">
                <label htmlFor={addressId}>Delivery address (optional)</label>
                <textarea
                  id={addressId}
                  name="address_line"
                  rows={2}
                  autoComplete="street-address"
                  placeholder="Apartment, street, landmark…"
                  value={addressLine}
                  onChange={(e) => setAddressLine(e.target.value)}
                />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
                <button
                  type="submit"
                  className="btn btn-primary"
                  style={{ width: "100%", minHeight: "44px" }}
                  disabled={pending}
                >
                  {pending ? "Saving profile…" : "Save & start ordering"}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  style={{ width: "100%" }}
                  disabled={pending}
                  onClick={() => onAuthenticated(pendingToken)}
                >
                  Skip for now
                </button>
              </div>
            </form>
          </div>
        </main>
      </div>
    );
  }

  return (
    <div className="auth-split">
      <BrandShowcasePane />
      <main className="auth-form-pane" id="main-content">
        <div className="auth-card">
          <div className="auth-header">
            <div className="brand-mark">
              <span className="brand-icon-sm">
                <Leaf aria-hidden="true" size={16} />
              </span>
              <span>Twiggy Genie</span>
            </div>
            <h1 id={headingId} tabIndex={-1} style={{ fontSize: "1.5rem" }}>
              {mode === "login" ? "Sign in to your account" : "Create your account"}
            </h1>
            <p className="hint">
              {mode === "login"
                ? "Welcome back. Your saved diet, allergens, and carts are ready."
                : "Start with your email and password. You'll set diet, allergens, and city next."}
            </p>
          </div>

          <div className="auth-tabs" role="tablist" aria-label="Authentication mode">
            <button
              type="button"
              role="tab"
              aria-selected={mode === "login"}
              className="btn auth-tab-btn"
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
              className="btn auth-tab-btn"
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

          <form
            onSubmit={handleCredentialsSubmit}
            aria-labelledby={headingId}
            method="post"
            noValidate
          >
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
                placeholder="you@example.com"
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
                {mode === "signup"
                  ? "Use at least 8 characters."
                  : "Enter your account password."}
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
                  placeholder="••••••••"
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
                  {showPassword ? (
                    <EyeOff aria-hidden="true" size={18} />
                  ) : (
                    <Eye aria-hidden="true" size={18} />
                  )}
                </button>
              </div>
            </div>

            <button
              type="submit"
              className="btn btn-primary"
              style={{ width: "100%", minHeight: "44px", marginTop: "0.25rem" }}
              disabled={pending}
            >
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
    </div>
  );
}
