"""PROC REG and PROC LOGISTIC. Use them as ``procedures.reg`` and ``procedures.logistic``."""

import math

import numpy as np
import pandas as pd
import pyarrow as pa

from .datastep import _find as find_columns
from .large import DiskTable
from .procedures import FOUR, P, Result, _alpha, _holds_numbers, _label, _names, _rows, _scipy
from .report import _is_number, _lower, _plain
from .report_plots import MOST_POINTS, fit_diagnostics, fitted_line, numbers_in, residuals_by, roc

SINGULAR = 1e-9


# --- PROC REG ---------------------------------------------------------------------------


def reg(
    data: pd.DataFrame,
    y: str,
    x: str | list[str],
    *,
    intercept: bool = True,
    vif: bool = False,
    clb: bool = False,
    alpha: float = 0.05,
    plots: bool = True,
    labels: dict | None = None,
) -> Result:
    """PROC REG: a linear regression by least squares.

    y, x: the column to explain, and the columns that explain it. They all have to hold numbers.
    vif: add variance inflation, which shows how much the ``x`` columns repeat each other.
    clb: add confidence limits, at 95% unless ``alpha`` says otherwise.
    plots: add the fit diagnostics, and the residuals by each ``x`` column.

    ``output`` has your rows with predicted, residual, student, rstudent, leverage and cooksd. A row with a missing
    value isn't used, as in SAS, but still gets a prediction if only ``y`` is missing. For a table on disk there is no
    ``output``, and the rows are never in memory together.
    """
    y, names = _model(data, y, x)
    _alpha(alpha)
    stats, labels = _scipy(), _lower(labels)
    for name in names:
        kept = data.schema.field(name).type if isinstance(data, DiskTable) else data[name].dtype
        logical = pa.types.is_boolean(kept) if isinstance(data, DiskTable) else pd.api.types.is_bool_dtype(kept)
        if not _holds_numbers(data, name) and not logical:
            raise TypeError(f"{name} has to hold numbers. PROC REG has no CLASS statement either.")
    terms = [*(["Intercept"] if intercept else []), *map(str, names)]
    size, fit = len(terms), None
    if isinstance(data, DiskTable):
        found = _fit_in_parts(data, y, names, intercept, terms)
    else:
        fit = _Fit(data, y, names, intercept, terms)
        found = fit.numbers
    n, estimates, inverse, sse, total, mean, spread = found
    error_df, model_df = n - size, size - intercept
    if total <= 0:
        raise ValueError(f"Every value of {y} is the same, so there is nothing to explain.")
    if sse < total * 1e-24:
        sse = 0.0
        if fit:
            fit.left = np.zeros(n)
    ssm, mse = total - sse, sse / error_df
    covariance = inverse @ inverse.T * mse
    errors = np.sqrt(np.diag(covariance))
    title = _label(labels, y)
    result = Result(f"Regression of {title}")
    _counts(result, len(data), n)

    with np.errstate(divide="ignore", invalid="ignore"):
        f = ssm / model_df / mse if model_df and mse else math.nan
        t = np.where(errors > 0, estimates / errors, math.nan)
    source = "Corrected Total" if intercept else "Uncorrected Total"
    anova = pd.DataFrame(
        {
            "source": ["Model", "Error", source],
            "df": [model_df, error_df, n - intercept],
            "ss": [ssm, sse, total],
            "ms": [ssm / model_df if model_df else math.nan, mse, math.nan],
            "f": [f, math.nan, math.nan],
            "p": [float(stats.f.sf(f, model_df, error_df)), math.nan, math.nan],
        }
    )
    words = {"source": "Source", "df": "DF", "ss": "Sum of Squares", "ms": "Mean Square", "f": "F Value", "p": "Pr > F"}
    result._add("ANOVA", "Analysis of variance", anova, words, {"ss": "best11.", "ms": "best11.", "f": "12.2", "p": P})

    share = ssm / total
    quality = pd.DataFrame(
        {
            "statistic": ["Root MSE", "Dependent Mean", "Coeff Var", "R-Square", "Adj R-Sq"],
            "value": [
                math.sqrt(mse),
                mean,
                100 * math.sqrt(mse) / mean if mean else math.nan,
                share,
                1 - (n - intercept) * (1 - share) / error_df,
            ],
        }
    )
    kinds = {"value": ["best9.", "best9.", "best9.", FOUR, FOUR]}
    result._add("FitStatistics", "Fit", quality, {"statistic": "Statistic", "value": "Value"}, kinds)
    if not intercept:
        result._note("Without an intercept, R-Square compares with zero, not with the mean.")

    chances = 2 * stats.t.sf(np.abs(t), error_df)
    found = pd.DataFrame({"parameter": terms, "df": 1, "estimate": estimates, "stderr": errors, "t": t, "p": chances})
    words = {"parameter": "Parameter", "df": "DF", "estimate": "Estimate", "stderr": "Standard Error"}
    words |= {"t": "t Value", "p": "Pr > |t|", "vif": "Variance Inflation"}
    kinds = {"estimate": "best9.", "stderr": "best9.", "t": "12.2", "p": P, "vif": "12.5"}
    if vif:
        found["vif"] = spread * (inverse**2).sum(axis=1)
    if clb:
        reach = stats.t.isf(alpha / 2, error_df) * errors
        found["lower"], found["upper"] = estimates - reach, estimates + reach
        words |= {"lower": f"Lower {_share(alpha)} CL", "upper": f"Upper {_share(alpha)} CL"}
        kinds |= {"lower": "best9.", "upper": "best9."}
    result._add("ParameterEstimates", "Parameter estimates", _named(found, labels), words, kinds)
    result.tables["ParameterEstimates"] = found

    if not fit:
        result._note("The table is on disk, so there are no charts, and no output with a prediction for each row.")
        return result
    a, b, left, used = fit.a, fit.b, fit.left, fit.used
    result.output = _with_residuals(data, fit.design, fit.known, used, estimates, left, fit.leverage, mse, error_df)
    if plots and mse > 0:
        if n > MOST_POINTS:
            result._note(f"The charts are left out above {MOST_POINTS:,} rows.")
        else:
            if intercept and len(names) == 1:
                limit = stats.t.isf(alpha / 2, error_df)

                def line(along):
                    points = np.column_stack([np.ones(len(along)), along])
                    spread = ((points @ inverse) ** 2).sum(axis=1)
                    return points @ estimates, limit * np.sqrt(mse * spread), limit * np.sqrt(mse * (1 + spread))

                result.parts.append(fitted_line(a[:, 1], b, line, _label(labels, names[0]), title, _share(alpha)))
            result.parts.append(fit_diagnostics(result.output, fit.target, size, title))
            shown = {_label(labels, name): one[used] for name, one in fit.columns.items()}
            result.parts.append(residuals_by(shown, left))
    return result


class _Fit:
    """Least squares in memory, with everything that is known about each row."""

    def __init__(self, data, y, names, intercept, terms):
        self.columns = {name: numbers_in(data, name) for name in names}
        self.target = numbers_in(data, y)
        ones = [np.ones(len(data))] if intercept else []
        self.design = np.column_stack([*ones, *self.columns.values()])
        self.known = ~np.isnan(self.design).any(axis=1)
        self.used = self.known & ~np.isnan(self.target)
        self.a, self.b = a, b = self.design[self.used], self.target[self.used]
        _enough(len(a), len(terms))
        q, inverse, estimates = _least_squares(a, b, terms)
        self.left = b - a @ estimates
        self.leverage = (q**2).sum(axis=1)
        center = b.mean() if intercept else 0.0
        spread = ((a - a.mean(axis=0) * intercept) ** 2).sum(axis=0)
        total = float(((b - center) ** 2).sum())
        self.numbers = len(a), estimates, inverse, float(self.left @ self.left), total, float(b.mean()), spread


def _enough(n, size):
    if n <= size:
        raise ValueError(f"The model needs more than {_rows(size)} without missing values, and there are {n:,}.")


def _fit_in_parts(data, y, names, intercept, terms):
    """The same numbers for a table on disk, which goes by four times. A part's R says all about it that counts."""

    def parts():
        for piece in data.pieces(columns=[*names, y]):
            ones = [np.ones(len(piece))] if intercept else []
            a = np.column_stack([*ones, *(numbers_in(piece, name) for name in names)])
            b = numbers_in(piece, y)
            used = ~np.isnan(a).any(axis=1) & ~np.isnan(b)
            if used.any():
                yield a[used], b[used]

    n, squares, sums, both = 0, 0.0, 0.0, 0.0
    for a, b in parts():
        n, both = n + len(a), both + b.sum()
        squares, sums = squares + (a**2).sum(axis=0), sums + a.sum(axis=0)
    _enough(n, len(terms))
    scale, mean = np.sqrt(squares), float(both / n)
    scale[scale == 0] = 1

    r, total, spread = np.empty((0, len(terms) + 1)), 0.0, 0.0
    for a, b in parts():
        r = np.linalg.qr(np.vstack([r, np.column_stack([a / scale, b])]), mode="r")
        total += float(((b - mean * intercept) ** 2).sum())
        spread = spread + ((a - sums / n * intercept) ** 2).sum(axis=0)
    inverse = _inverse(r[: len(terms), : len(terms)], terms)
    estimates = inverse @ r[: len(terms), -1]
    missed = sum(((a / scale).T @ (b - a / scale @ estimates) for a, b in parts()), np.zeros(len(terms)))
    estimates = estimates + inverse @ (inverse.T @ missed)  # once more, for the last digits
    sse = sum(float(((b - a / scale @ estimates) ** 2).sum()) for a, b in parts())
    return n, estimates / scale, inverse / scale[:, None], sse, total, mean, spread


def _model(data, y, x):
    y, names = find_columns(data, y)[0], _names(data, x)
    if not names:
        raise ValueError("Name at least one column for x.")
    if len(set(names)) < len(names) or y in names:
        raise ValueError("Each column can be in the model once.")
    taken = {"predicted", "residual", "student", "rstudent", "leverage", "cooksd"} & set(data.columns)
    if taken:
        raise ValueError(f"Rename the column {min(taken)} first, because the output has one with that name.")
    return y, names


def _share(alpha) -> str:
    return f"{100 * (1 - alpha):g}%"


def _named(found, labels):
    return found.assign(parameter=[_label(labels, name) for name in found["parameter"]])


def _counts(result, read, used):
    rows = [("Number of rows read", read), ("Number of rows used", used)]
    if read > used:
        rows.append(("Number of rows with missing values", read - used))
    frame = pd.DataFrame(rows, columns=["what", "count"])
    result._add("NObs", "", frame, {"what": "Rows", "count": "Count"}, {"count": "comma12."})


def _least_squares(a, b, terms):
    """Q, the inverse of R, and the estimates. Columns get one size first, so a large one can't hide others."""
    size = np.sqrt((a**2).sum(axis=0))
    empty = size == 0
    size[empty] = 1
    q, r = np.linalg.qr(a / size)
    inverse = _inverse(r, terms)
    estimates = inverse @ (q.T @ b)
    estimates = estimates + inverse @ (q.T @ (b - a / size @ estimates))  # once more, for the last digits
    return q, inverse / size[:, None], estimates / size


def _inverse(r, terms):
    own = np.abs(np.diag(r))
    if (own < SINGULAR).any():
        name = terms[int(np.argmax(own < SINGULAR))]
        before = ", ".join(terms[: terms.index(name)])
        why = f"can be worked out from {before}" if before else "is always zero"
        raise ValueError(f"{name} {why}, so the model can't tell them apart. Leave it out.")
    return np.linalg.solve(r, np.eye(len(r)))


def _with_residuals(data, design, known, used, estimates, left, leverage, mse, error_df):
    made = data.copy()
    blank = np.full(len(data), math.nan)

    def column(where, values):
        filled = blank.copy()
        filled[where] = values
        return filled

    size = design.shape[1]
    made["predicted"] = column(known, design[known] @ estimates)
    made["residual"] = column(used, left)
    with np.errstate(divide="ignore", invalid="ignore"):
        free = np.where(leverage < 1 - 1e-12, 1 - leverage, math.nan)
        student = left / np.sqrt(mse * free)
        without = (error_df * mse - left**2 / free) / (error_df - 1) if error_df > 1 else np.full(len(left), math.nan)
        rstudent = left / np.sqrt(np.where(without > 0, without, math.nan) * free)
        cooks = student**2 * leverage / (free * size)
    made["student"], made["rstudent"] = column(used, student), column(used, rstudent)
    made["leverage"], made["cooksd"] = column(used, leverage), column(used, cooks)
    return made


# --- PROC LOGISTIC ------------------------------------------------------------------------


def logistic(
    data: pd.DataFrame,
    y: str,
    x: str | list[str],
    *,
    event,
    class_=(),
    param: str = "effect",
    units: dict | None = None,
    alpha: float = 0.05,
    plots: bool = True,
    labels: dict | None = None,
) -> Result:
    """PROC LOGISTIC, for something that has two outcomes.

    y, x: the column with the outcome, and the columns that explain it.
    event: the outcome to predict, such as 1 or "Yes". SAS picks the first one unless told, which is easy to overlook,
        so here you always say.
    class_: the ``x`` columns that hold groups. ``{"segment": "PERSONAL"}`` also says which group to compare with.
        Without that it's the last one, as in SAS.
    param: how groups go into the model. "effect" is what SAS does, and "ref" is ``/ param=ref``. The odds ratios and
        predictions are the same.
    units: how large a step the odds ratio of a number stands for, such as ``{"score": 100}``.

    ``output`` has your rows with ``predicted``, the chance of the event.
    """
    y, names = _model(data, y, x)
    _alpha(alpha)
    if param not in ("effect", "ref"):
        raise ValueError('param is "effect" or "ref".')
    stats, labels = _scipy(), _lower(labels)
    if isinstance(data, DiskTable):  # this one goes over the rows many times, so its own columns have to fit
        data = data.read(list(dict.fromkeys([y, *names])))
    references = class_ if isinstance(class_, dict) else dict.fromkeys([class_] if isinstance(class_, str) else class_)
    grouped = {find_columns(data, name)[0]: value for name, value in references.items()}
    if extra := set(grouped) - set(names):
        raise ValueError(f"{min(map(str, extra))} is in class_ but not in x.")
    steps = {find_columns(data, name)[0]: step for name, step in (units or {}).items()}
    if set(steps) - (set(names) - set(grouped)):
        raise ValueError("units are for the x columns that hold numbers.")

    missing = {name: _gone(data[name]) for name in [y, *names]}
    known = ~np.logical_or.reduce([missing[name] for name in names])
    used = known & ~missing[y]
    outcome = _outcome(data[y], used, event, y)
    effects = [_effect(data, name, used, grouped, param, steps.get(name, 1)) for name in names]
    unseen = np.logical_or.reduce([effect.unseen for effect in effects])  # a group with no outcome has no estimate
    known &= ~unseen
    design = np.column_stack([np.ones(len(data)), *(effect.columns for effect in effects)])
    terms = ["Intercept", *(term for effect in effects for term in effect.terms)]
    a, b = design[used], outcome[used]
    n, size = a.shape
    if n <= size:
        raise ValueError(f"The model needs more than {_rows(size)} without missing values, and there are {n:,}.")
    _least_squares(a, b, terms)  # says so if a column repeats others
    estimates, covariance, fitted = _maximum_likelihood(a, b)

    result = Result(f"Logistic regression of {_label(labels, y)}")
    _counts(result, len(data), n)
    events = int(b.sum())
    others = sorted({str(value) for value in _plain(data[y][used & (outcome == 0)])})
    profile = pd.DataFrame({"outcome": [f"{event} (predicted)", others[0]], "count": [events, n - events]})
    result._add("ResponseProfile", "Outcomes", profile, {"outcome": "Outcome", "count": "Count"}, {"count": "comma12."})
    codes = [effect for effect in effects if effect.levels]
    if codes:
        rows = [
            (_label(labels, effect.name), ", ".join(map(str, effect.levels)), str(effect.levels[effect.reference]))
            for effect in codes
        ]
        frame = pd.DataFrame(rows, columns=["class", "values", "reference"])
        result._add(
            "ClassLevelInfo", "Groups", frame, {"class": "Class", "values": "Values", "reference": "Compared with"}
        )

    chance = events / n
    alone = -2 * (events * math.log(chance) + (n - events) * math.log(1 - chance))
    deviance = _deviance(a @ estimates, b)
    fit = pd.DataFrame(
        {
            "criterion": ["AIC", "SC", "-2 Log L"],
            "intercept_only": [alone + 2, alone + math.log(n), alone],
            "with_covariates": [deviance + 2 * size, deviance + size * math.log(n), deviance],
        }
    )
    words = {
        "criterion": "Criterion",
        "intercept_only": "Intercept Only",
        "with_covariates": "Intercept and Covariates",
    }
    result._add("FitStatistics", "Fit", fit, words, dict.fromkeys(list(words)[1:], "12.3"))

    df = size - 1
    slope = a.T @ (b - chance)
    score = float(slope @ np.linalg.pinv(a.T @ a * chance * (1 - chance)) @ slope)
    tests = [
        ("Likelihood Ratio", max(alone - deviance, 0.0)),
        ("Score", score),
        ("Wald", _wald(estimates, covariance, range(1, size))),
    ]
    frame = pd.DataFrame(
        [(name, value, df, float(stats.chi2.sf(value, df))) for name, value in tests],
        columns=["test", "chisq", "df", "p"],
    )
    words = {"test": "Test", "chisq": "Chi-Square", "df": "DF", "p": "Pr > ChiSq"}
    result._add("GlobalTests", "Does the model explain anything? (BETA=0)", frame, words, {"chisq": FOUR, "p": P})

    start = 1
    for effect in effects:
        effect.places = range(start, start + len(effect.terms))
        start += len(effect.terms)
    if codes:
        rows = []
        for effect in effects:
            value = _wald(estimates, covariance, effect.places)
            rows.append((str(effect.name), len(effect.places), value, float(stats.chi2.sf(value, len(effect.places)))))
        frame = pd.DataFrame(rows, columns=["effect", "df", "chisq", "p"])
        words = {"effect": "Effect", "df": "DF", "chisq": "Wald Chi-Square", "p": "Pr > ChiSq"}
        shown = frame.assign(effect=[_label(labels, name) for name in frame["effect"]])
        result._add("Type3", "Type 3 analysis of effects", shown, words, {"chisq": FOUR, "p": P})
        result.tables["Type3"] = frame

    errors = np.sqrt(np.diag(covariance))
    waldish = (estimates / errors) ** 2
    found = pd.DataFrame(
        {
            "parameter": ["Intercept", *(str(effect.name) for effect in effects for _ in effect.terms)],
            "level": ["", *(level for effect in effects for level in effect.shown)],
            "df": 1,
            "estimate": estimates,
            "stderr": errors,
            "chisq": waldish,
            "p": stats.chi2.sf(waldish, 1),
        }
    )
    words = {"parameter": "Parameter", "level": "Level", "df": "DF", "estimate": "Estimate"}
    words |= {"stderr": "Standard Error", "chisq": "Wald Chi-Square", "p": "Pr > ChiSq"}
    kinds = {"estimate": "best9.", "stderr": "best9.", "chisq": FOUR, "p": P}
    shown = _named(found, labels)
    result._add(
        "ParameterEstimates",
        "Parameter estimates",
        shown if codes else shown.drop(columns="level"),
        words,
        kinds,
        names=1 + bool(codes),
    )
    if codes:
        result.parts[-1].groups = 0
    result.tables["ParameterEstimates"] = found

    ratios = _odds(effects, estimates, covariance, stats.norm.isf(alpha / 2), labels)
    words = {"effect": "Effect", "estimate": "Odds Ratio"}
    words |= {"lower": f"Lower {_share(alpha)} CL", "upper": f"Upper {_share(alpha)} CL"}
    result._add("OddsRatios", "Odds ratios", ratios, words, dict.fromkeys(list(words)[1:], "comma12.3"))
    missed, hit, area = _association(result, fitted, b)

    made = data.copy()
    predicted = np.full(len(data), math.nan)
    predicted[known] = _chance(design[known] @ estimates)
    made["predicted"] = predicted
    result.output = made
    if unseen.any():
        result._note(f"{_rows(int(unseen.sum()))} in a group that has no known outcome, so they have no prediction.")
    if plots:
        result.parts.append(roc(missed, hit, area))
    return result


class _effect:
    """One column of the model, as the numbers that go in."""

    def __init__(self, data, name, used, grouped, param, step):
        self.name, self.step, self.levels, self.places = name, step, [], range(0)
        self.unseen = np.zeros(len(data), bool)
        if name not in grouped:
            if not _is_number(data[name]) and not pd.api.types.is_bool_dtype(data[name].dtype):
                raise TypeError(f"{name} doesn't hold numbers. If it holds groups, name it in class_.")
            self.columns, self.terms, self.shown = numbers_in(data, name)[:, None], [str(name)], [""]
            return
        plain = _plain(data[name])
        present = {value for value, one in zip(plain, used, strict=True) if one}
        self.levels = sorted(present, key=lambda value: (isinstance(value, str), value))
        if len(self.levels) < 2:
            raise ValueError(f"{name} has only one group in the rows that are used.")
        wanted = grouped[name]
        if wanted is not None and wanted not in self.levels:
            raise ValueError(f"{name} has no group {wanted!r}. It has {', '.join(map(str, self.levels))}.")
        self.reference = len(self.levels) - 1 if wanted is None else self.levels.index(wanted)
        places = {value: place for place, value in enumerate(self.levels)}
        codes = np.array([places.get(value, -1) for value in plain])
        self.unseen = codes < 0
        kept = [place for place in range(len(self.levels)) if place != self.reference]
        self.columns = np.column_stack([(codes == place).astype(float) for place in kept])
        self.effect = param == "effect"
        if self.effect:
            self.columns[codes == self.reference] = -1
        self.kept = kept
        self.shown = [str(self.levels[place]) for place in kept]
        self.terms = [f"{name} {level}" for level in self.shown]


def _gone(values: pd.Series) -> np.ndarray:
    return (values.isna() | (values.astype(object) == "")).to_numpy(bool)


def _outcome(values, used, event, name) -> np.ndarray:
    plain = np.array(_plain(values), dtype=object)
    present = set(plain[used].tolist())
    if event not in present:
        raise ValueError(
            f"{name} is never {event!r}. It has {', '.join(sorted(map(str, present))[:5]) or 'no values'}."
        )
    if len(present) != 2:
        raise ValueError(f"{name} has to have two outcomes, and it has {len(present):,}.")
    return np.array([value == event for value in plain], dtype=float)


def _chance(linear):
    return 1 / (1 + np.exp(-np.clip(linear, -700, 700)))


def _deviance(linear, b) -> float:
    return float(2 * (np.logaddexp(0, linear) - b * linear).sum())


def _maximum_likelihood(a, b):
    """Newton's method, the same as Fisher scoring here. Steps that make things worse are cut in half."""
    size = np.sqrt((a**2).mean(axis=0))
    scaled = a / size
    now = np.zeros(a.shape[1])
    share = b.mean()
    now[0] = math.log(share / (1 - share)) * size[0]
    deviance = _deviance(scaled @ now, b)
    for _ in range(50):
        chance = _chance(scaled @ now)
        weight = chance * (1 - chance)
        information = scaled.T @ (scaled * weight[:, None])
        try:
            step = np.linalg.solve(information, scaled.T @ (b - chance))
        except np.linalg.LinAlgError:
            break
        while (after := _deviance(scaled @ (now + step), b)) > deviance + 1e-9 and np.abs(step).max() > 1e-12:
            step /= 2
        now, change, deviance = now + step, np.abs(step).max(), after
        if change < 1e-9 * max(1, np.abs(now).max()):
            chance = _chance(scaled @ now)
            if chance.min() < 1e-7 or chance.max() > 1 - 1e-7:
                _separated(scaled, b)
            information = scaled.T @ (scaled * (chance * (1 - chance))[:, None])
            covariance = np.linalg.inv(information)
            return now / size, covariance / np.outer(size, size), chance
    _separated(scaled, b)
    raise ValueError("The model didn't settle on an answer. Try fewer columns, or larger groups.")


def _separated(a, b):
    """Stop if some mix of the columns tells the outcomes apart without a mistake. Then the estimates are infinite."""
    from scipy.optimize import linprog

    signed = np.unique(a * np.where(b > 0, 1.0, -1.0)[:, None], axis=0)
    found = linprog(-signed.sum(axis=0), A_ub=-signed, b_ub=np.zeros(len(signed)), bounds=(-1, 1), method="highs")
    if found.success and -found.fun > 1e-7 * len(signed):
        raise ValueError(
            "The columns in x can tell the two outcomes apart too well, at least for some rows, so there are no "
            "estimates. SAS calls this separation. Look for a group where everyone has the same outcome, or a column "
            "that already holds the answer."
        )


def _wald(estimates, covariance, places) -> float:
    places = list(places)
    part = estimates[places]
    return float(part @ np.linalg.solve(covariance[np.ix_(places, places)], part))


def _odds(effects, estimates, covariance, reach, labels) -> pd.DataFrame:
    rows = []
    for effect in effects:
        name = _label(labels, effect.name)
        first = effect.places[0]
        if not effect.levels:
            weights = np.zeros(len(estimates))
            weights[first] = effect.step
            text = name if effect.step == 1 else f"{name}, for {effect.step:g} more"
            compared = [(text, weights)]
        else:
            compared = []
            for number, level in enumerate(effect.shown):
                weights = np.zeros(len(estimates))
                weights[first + number] = 1
                if effect.effect:  # the reference is minus the sum of the others
                    weights[list(effect.places)] += 1
                compared.append((f"{name} {level} vs {effect.levels[effect.reference]}", weights))
        for text, weights in compared:
            middle, error = float(weights @ estimates), math.sqrt(float(weights @ covariance @ weights))
            with np.errstate(over="ignore"):
                rows.append((text, *(float(np.exp(middle + side * reach * error)) for side in (0, -1, 1))))
    return pd.DataFrame(rows, columns=["effect", "estimate", "lower", "upper"])


def _association(result, fitted, b):
    """How often a row with the event gets a higher chance than one without. Then the ROC curve."""
    events, others = np.sort(fitted[b == 1]), np.sort(fitted[b == 0])
    pairs = len(events) * len(others)
    below = np.searchsorted(others, events, "left")
    upto = np.searchsorted(others, events, "right")
    more, ties = int(below.sum()), int((upto - below).sum())
    less = pairs - more - ties
    n = len(fitted)
    area = (more + ties / 2) / pairs
    frame = pd.DataFrame(
        {
            "statistic": [
                "Percent Concordant",
                "Percent Discordant",
                "Percent Tied",
                "Pairs",
                "Somers' D",
                "Gamma",
                "Tau-a",
                "c",
            ],
            "value": [
                *(100 * one / pairs for one in (more, less, ties)),
                pairs,
                (more - less) / pairs,
                (more - less) / (more + less) if more + less else math.nan,
                (more - less) / (n * (n - 1) / 2),
                area,
            ],
        }
    )
    kinds = {"value": ["12.1"] * 3 + ["comma15."] + ["12.3"] * 4}
    result._add(
        "Association", "Predicted chances and what happened", frame, {"statistic": "Statistic", "value": "Value"}, kinds
    )
    order = np.argsort(-fitted, kind="stable")
    ends = np.r_[np.flatnonzero(np.diff(fitted[order])), n - 1]
    hit = np.r_[0, np.cumsum(b[order])[ends] / len(events)]
    missed = np.r_[0, np.cumsum(1 - b[order])[ends] / len(others)]
    return missed, hit, area
