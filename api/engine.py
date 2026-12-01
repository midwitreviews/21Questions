"""Pure game engine: no Flask, no database. Easy to test and simulate.

P[o, q] = estimated chance object o gets a YES on question q (0.5 = unknown).
An answer a in [0, 1] (1 yes, .75 probably, .5 don't know, .25 probably not, 0 no)
has likelihood a*P + (1-a)*(1-P). At a = .5 that is constant, so "don't know"
is automatically ignored.
"""
import numpy as np

SMOOTH = 1.0   # pseudo-count: P = (yes + 1) / (yes + no + 2)
EPS = 0.05     # tolerance for a user's wrong answer


def probs(yes, no):
    return (yes + SMOOTH) / (yes + no + 2 * SMOOTH)


def entropy(p, axis=0):
    return -(p * np.log2(p + 1e-12)).sum(axis=axis)


def posterior(P, answers, rejected):
    """answers: {column: value}. Returns a probability vector, or None if nothing is left."""
    post = np.ones(P.shape[0])
    for c, a in answers.items():
        like = a * P[:, c] + (1 - a) * (1 - P[:, c])
        post *= EPS + (1 - 2 * EPS) * like
    post[list(rejected)] = 0
    s = post.sum()
    return post / s if s > 0 else None


def step(P, answers, rejected=(), min_conf=0.85, max_q=25):
    """Next move: {'done': False, 'q': col, 'top': [...]} or {'done': True, 'guess': row|None, 'p': float}."""
    post = posterior(P, answers, rejected)
    if post is None:
        return {'done': True, 'guess': None, 'p': 0.0}
    order = post.argsort()[::-1]
    top, n = int(order[0]), len(answers)

    free = [c for c in range(P.shape[1]) if c not in answers]
    best, gain = None, 0.0
    if free:
        Pf = P[:, free]
        py = np.clip(post @ Pf, 1e-9, 1 - 1e-9)              # chance of YES on each question
        g = entropy(post) - py * entropy(post[:, None] * Pf / py) \
            - (1 - py) * entropy(post[:, None] * (1 - Pf) / (1 - py))   # expected information gain
        k = int(g.argmax())
        best, gain = free[k], float(g[k])

    sure = n >= 3 and post[top] >= min_conf
    stuck = best is None or n >= max_q or (n >= 3 and gain < 0.01)
    if sure or stuck:
        return {'done': True, 'guess': top, 'p': float(post[top])}
    return {'done': False, 'q': best, 'top': [(int(i), float(post[i])) for i in order[:3] if post[i] > 0]}
