DEFAULT_LINE_ENDING = "LF"
LINE_ENDING_BYTES = {
    "CR": b"\r",
    "LF": b"\n",
    "CRLF": b"\r\n",
}


def require_line_ending(value, name="line_ending"):
    if not isinstance(value, str) or value not in LINE_ENDING_BYTES:
        raise ValueError(f"{name}はCR、LF、CRLFのいずれかにしてください")
    return value


def get_line_ending_bytes(value):
    return LINE_ENDING_BYTES[require_line_ending(value)]


def extract_complete_lines(buffer, line_ending):
    delimiter = get_line_ending_bytes(line_ending)
    lines = []

    while True:
        delimiter_index = buffer.find(delimiter)
        if delimiter_index < 0:
            return lines

        line_end = delimiter_index + len(delimiter)
        lines.append(bytes(buffer[:line_end]))
        del buffer[:line_end]
