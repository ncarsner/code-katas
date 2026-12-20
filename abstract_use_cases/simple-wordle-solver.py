from string import ascii_uppercase as lets

remaining = lets

while remaining and (guess := input("Enter a word: ").upper()):
    print(len(remaining := "".join(c for c in remaining if c not in guess)), remaining)
