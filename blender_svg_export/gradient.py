"""Fit one SVG radial gradient (ellipse + focal point) to sampled brightness values."""

import numpy as np

LUMINANCE = np.array((0.2126, 0.7152, 0.0722))

# Stops are packed toward the rim, where spotlight edges change fastest.
OFFSETS = 1.0 - (1.0 - np.linspace(0.0, 1.0, 25)) ** 1.4


def offsets_at(params, samples):
    """Gradient offset (0..1) that SVG gives each sample point."""
    if isinstance(params[0], str):  # ("linear", x1, y1, x2, y2)
        start, end = np.array(params[1:3]), np.array(params[3:5])
        along = end - start
        return np.clip((samples - start) @ along / (along @ along), 0.0, 1.0)
    cx, cy, log_a, log_b, angle, u, v = params
    cos, sin = np.cos(angle), np.sin(angle)
    x, y = samples[:, 0] - cx, samples[:, 1] - cy
    qx = (x * cos + y * sin) / np.exp(log_a)
    qy = (-x * sin + y * cos) / np.exp(log_b)
    fx, fy = focal(u, v)
    dx, dy = qx - fx, qy - fy
    rest = 1.0 - fx * fx - fy * fy
    dot = dx * fx + dy * fy
    t = (dot + np.sqrt(dot * dot + (dx * dx + dy * dy) * rest)) / rest
    return np.clip(t, 0.0, 1.0)


def focal(u, v):
    """Keep the focal point inside the unit circle."""
    length = np.hypot(u, v)
    if length < 1e-12:
        return 0.0, 0.0
    scale = 0.95 * np.tanh(length) / length
    return u * scale, v * scale


def _smoothing():
    """Penalty on the change of slope between neighbouring stops."""
    count = len(OFFSETS)
    second = np.zeros((count - 2, count))
    for i in range(count - 2):
        before, after = OFFSETS[i + 1] - OFFSETS[i], OFFSETS[i + 2] - OFFSETS[i + 1]
        second[i, i:i + 3] = np.array((1 / before, -1 / before - 1 / after, 1 / after)) * (before + after) * 0.5
    return second.T @ second * 0.004 ** 2 + np.eye(count) * 1e-10


SMOOTHING = _smoothing()
_STEPS = np.array(((1.0, -1.0, 0.0), (0.0, 1.0, -1.0)))
FLAT_END = _STEPS.T @ _STEPS * 2e-3


def solve_stops(t, values, weights, dark_rim=False, smooth=1.0, prior=None, pull=0.0):
    """Weighted least squares for the stop values, lightly smoothed."""
    count = len(OFFSETS)
    low = np.clip(np.searchsorted(OFFSETS, t, side="right") - 1, 0, count - 2)
    high = (t - OFFSETS[low]) / (OFFSETS[low + 1] - OFFSETS[low])
    rest = 1 - high
    # Normal equations for piecewise-linear interpolation are tridiagonal.
    diagonal = (np.bincount(low, weights * rest * rest, count)
                + np.bincount(low + 1, weights * high * high, count))
    beside = np.bincount(low, weights * rest * high, count - 1)
    matrix = SMOOTHING * smooth
    if smooth > 1:
        # Level off at the rim, so no arc shows where the gradient stops.
        matrix[-3:, -3:] += FLAT_END
    index = np.arange(count)
    matrix[index, index] += diagonal
    matrix[index[:-1], index[1:]] += beside
    matrix[index[1:], index[:-1]] += beside
    target = (np.bincount(low, weights * rest * values, count)
              + np.bincount(low + 1, weights * high * values, count))
    if prior is not None:
        matrix[index, index] += pull
        target += pull * prior
    free = count - 1 if dark_rim else count  # a dark rim pins the last stop to zero
    stops = np.zeros(count)
    stops[:free] = np.clip(np.linalg.solve(matrix[:free, :free], target[:free]), 0.0, 1.0)
    fitted = stops[low] * rest + stops[low + 1] * high
    return stops, float(np.sum(weights * (fitted - values) ** 2))


def _nelder_mead(function, start, steps, iterations):
    simplex = [np.array(start, dtype=float)]
    for i, step in enumerate(steps):
        point = simplex[0].copy()
        point[i] += step
        simplex.append(point)
    scores = [function(p) for p in simplex]
    for _ in range(iterations):
        order = np.argsort(scores)
        simplex = [simplex[i] for i in order]
        scores = [scores[i] for i in order]
        if scores[-1] - scores[0] < max(1e-8, scores[0] * 1e-3):
            break
        centre = np.mean(simplex[:-1], axis=0)
        reflected = centre * 2 - simplex[-1]
        score = function(reflected)
        if score < scores[0]:
            expanded = centre + (centre - simplex[-1]) * 2
            expanded_score = function(expanded)
            if expanded_score < score:
                simplex[-1], scores[-1] = expanded, expanded_score
            else:
                simplex[-1], scores[-1] = reflected, score
        elif score < scores[-2]:
            simplex[-1], scores[-1] = reflected, score
        else:
            contracted = (centre + simplex[-1]) * 0.5
            contracted_score = function(contracted)
            if contracted_score < scores[-1]:
                simplex[-1], scores[-1] = contracted, contracted_score
            else:
                for i in range(1, len(simplex)):
                    simplex[i] = (simplex[0] + simplex[i]) * 0.5
                    scores[i] = function(simplex[i])
    best = int(np.argmin(scores))
    return simplex[best], scores[best]


def _start(cx, cy, a, b, angle, focus):
    """Optimiser parameters for an ellipse with its focal point at `focus`."""
    u, v = 0.0, 0.0
    if focus is not None:
        dx, dy = focus[0] - cx, focus[1] - cy
        u = (dx * np.cos(angle) + dy * np.sin(angle)) / a
        v = (-dx * np.sin(angle) + dy * np.cos(angle)) / b
        length = np.hypot(u, v)
        if length > 1e-12:
            wanted = np.arctanh(min(length / 0.95, 0.99))
            u, v = u / length * wanted, v / length * wanted
    return np.array([cx, cy, np.log(a), np.log(b), angle, u, v])


def fit(samples, values, weights, guesses, rim=None, quick=False, under=1.0, smooth=1.0):
    """samples (N,2) pixels, values 0..1, guesses: [(cx, cy, a, b, angle, focus_xy)].

    `rim` is the ellipse where the light ends (a soft spotlight), if known.
    `under` above 1 makes overshooting that many times worse than falling short.

    Returns (params, dark) for `stops_for` and `describe`.
    """
    weights = weights / weights.sum()

    def score(params):
        if abs(params[2]) > 14 or abs(params[3]) > 14:
            return 1e9
        t = offsets_at(params, samples)
        stops, error = solve_stops(t, values, weights, dark, smooth)
        if under == 1.0:
            return error
        over = np.interp(t, OFFSETS, stops) > values
        return solve_stops(t, values, np.where(over, weights * under, weights), dark, smooth)[1]

    dark = False  # True holds the outer stop at black

    starts = []
    for cx, cy, a, b, angle, focus in guesses:
        for scale in (0.6, 1.0, 2.0):
            starts.append(_start(cx, cy, a * scale, b * scale, angle, focus))
    starts.sort(key=score)
    starts = starts[:1 if quick else 2]

    def refine(start):
        size = np.exp(min(start[2], start[3]))
        steps = [size * 0.2, size * 0.2, 0.3, 0.3, 0.3, 0.3, 0.3]
        params, value = _nelder_mead(score, start, steps, 60 if quick else 250)
        if quick:
            return params, value
        return _nelder_mead(score, params, [s * 0.3 for s in steps], 150)

    best, best_score = None, np.inf
    for start in starts:
        params, value = refine(start)
        if value < best_score:
            best, best_score = params, value
    best_dark = False

    if rim is not None:
        dark = True
        exact = _start(*rim)
        # Keep the true outline unless adjusting it is clearly better.
        value = score(exact)
        params, adjusted = refine(exact)
        if adjusted < value * 0.6:
            exact, value = params, adjusted
        if value < best_score * 2.0:
            best, best_score, best_dark = exact, value, True

    return best, best_dark


def fit_linear(samples, values, weights, under=1.0, smooth=1.0):
    """Best linear gradient: ((("linear", x1, y1, x2, y2), False), error)."""
    weights = weights / weights.sum()
    centre = (samples * weights[:, None]).sum(axis=0)

    def attempt(angle):
        axis = np.array((np.cos(angle), np.sin(angle)))
        along = (samples - centre) @ axis
        low, high = along.min(), max(along.max(), along.min() + 1.0)
        start, end = centre + axis * low, centre + axis * high
        params = ("linear", start[0], start[1], end[0], end[1])
        t = offsets_at(params, samples)
        stops, error = solve_stops(t, values, weights, False, smooth)
        if under != 1.0:
            over = np.interp(t, OFFSETS, stops) > values
            error = solve_stops(t, values, np.where(over, weights * under, weights), False, smooth)[1]
        return error, params

    step = np.pi / 24
    best = min((attempt(i * step) for i in range(24)), key=lambda r: r[0])
    for _ in range(3):
        step /= 3
        angle = np.arctan2(best[1][4] - best[1][2], best[1][3] - best[1][1])
        best = min([best, attempt(angle - step), attempt(angle + step)], key=lambda r: r[0])
    return (best[1], False), best[0]


def error_of(fitted, samples, values, weights, under=1.0, smooth=1.0):
    """The error `fit_linear` reports, for any fitted shape."""
    params, dark = fitted
    weights = weights / weights.sum()
    t = offsets_at(params, samples)
    stops, error = solve_stops(t, values, weights, dark, smooth)
    if under != 1.0:
        over = np.interp(t, OFFSETS, stops) > values
        error = solve_stops(t, values, np.where(over, weights * under, weights), dark, smooth)[1]
    return error


def stops_for(fitted, samples, channels, weights, under=1.0, smooth=1.0):
    """Stop colours (stops, channels) that best match (N, channels) on a fitted shape."""
    params, dark = fitted
    t = offsets_at(params, samples)
    weights = weights / weights.sum()
    columns = []
    for channel in channels.T:
        stops = solve_stops(t, channel, weights, dark, smooth)[0]
        if under != 1.0:
            over = np.interp(t, OFFSETS, stops) > channel
            stops = solve_stops(t, channel, np.where(over, weights * under, weights), dark, smooth)[0]
        columns.append(stops)
    return np.column_stack(columns)


def tinted_stops(fitted, samples, channels, weights, tint, pull, under=1.0, smooth=1.0, rest=None, settle=0.0,
                 full=None):
    """Stop colours that keep one hue unless the data clearly says otherwise.

    Fitting red, green and blue on their own lets them drift apart wherever one
    is already near white, which shows as coloured streaks. So the brightness
    is fitted first, and each channel is drawn toward `tint` times that.

    `weights` is (N, 3): how much each channel can be seen at each sample.
    Stops that few samples reach are drawn toward the brightness `rest`, as
    firmly as `settle`, or they would swing to anything at all. The data is
    weighed against that as a share of `full`, the weight it would have if every
    sample could be seen perfectly; left out, the data counts as all there is.
    """
    params, dark = fitted
    t = offsets_at(params, samples)
    overall = weights.mean(axis=1)
    scale = overall.sum() if full is None else full
    level = channels @ LUMINANCE

    def solve(values, w, prior, pull):
        stops = solve_stops(t, values, w, dark, smooth, prior, pull)[0]
        if under != 1.0:
            over = np.interp(t, OFFSETS, stops) > values
            stops = solve_stops(t, values, np.where(over, w * under, w), dark, smooth, prior, pull)[0]
        return stops

    base = solve(level, overall / scale, None if rest is None else np.full(len(OFFSETS), rest), settle)
    return np.column_stack([solve(channels[:, c], weights[:, c] / scale, np.clip(base * tint[c], 0, 1), pull)
                            for c in range(3)])


def describe(fitted):
    """(cx, cy, a, b, angle, fx, fy) for the SVG."""
    cx, cy, log_a, log_b, angle, u, v = fitted[0]
    return (cx, cy, np.exp(log_a), np.exp(log_b), angle) + focal(u, v)
