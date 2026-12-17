from pdfa11y.extract_digital import _math_display


def test_matrix_of_zeros_and_ones_is_not_a_table():
    rows = [["0", "0", "0", "-1", "1"], ["0", "1", "0", "0", "\u03bb3"], ["b81", "0", "0", "\u22121", "0"]]
    assert _math_display(rows)


def test_equation_rows_with_numbers_are_not_a_table():
    rows = [["x", "= a + b", "(B12)"], ["y", "= c", "(B13)"], ["z", "= d", "(B14)"]]
    assert _math_display(rows)


def test_results_table_with_column_numbers_stays_a_table():
    rows = [["", "(1)", "(2)", "(3)"], ["Income", "0.42", "0.37", "0.51"], ["Age", "0.03", "0.02", "0.04"],
            ["N", "1,204", "1,198", "1,210"]]
    assert not _math_display(rows)
