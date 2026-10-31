"""Benign literal sources selected locally and transmitted as code."""
EXAMPLES = {
    'hello_world': "print('Hello, world!')",
    'fibonacci_10': 'a, b = 0, 1\nfor _ in range(10):\n    a, b = b, a + b\nprint(a)',
    'sum_1_to_10': 'print(sum(range(1, 11)))',
}
