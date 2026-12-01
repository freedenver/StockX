import os
path = r"d:\python\stockx\docs"
for root, dirs, files in os.walk(path):
    for f in files:
        if f.endswith('.md'):
            print(os.path.join(root, f))