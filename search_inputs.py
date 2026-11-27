with open(r'C:\Users\parth\OneDrive\Desktop\neg_price_engine\app.py', 'rb') as f:
    content = f.read().decode('utf-8', errors='replace')
    lines = content.split('\n')

patterns = [
    'st.number_input("Flexible capacity',
    'st.number_input("Min runtime',
    'st.number_input("Max runtime',
    'st.number_input("Baseline price'
]

for pattern in patterns:
    matches = []
    for i, line in enumerate(lines, 1):
        if pattern in line:
            matches.append((i, line.rstrip()))
    print(f'=== {pattern} === Count: {len(matches)}')
    for i, line in matches:
        start = max(0, i - 3)
        end = min(len(lines), i + 2)
        for j in range(start, end):
            prefix = '>>> ' if j == i - 1 else '    '
            print(f'{prefix}{j+1:4d}: {lines[j].rstrip()}')
        print()