"""A separate set of small Python tasks for a fresh comparison after iteration."""

VALIDATION = [
    (
        "chunks",
        "Group an iterable into successive tuples of size n, keeping a short final tuple. "
        "Return a list. Raise ValueError for n <= 0. Support one-shot iterators.",
        "def solve(items, n):\n    return [items[:n]]\n",
        "assert solve([1,2,3],2)==[(1,2),(3,)]",
        "assert solve(iter('abcd'),2)==[('a','b'),('c','d')]\n"
        "assert solve([],3)==[] and solve([None],5)==[(None,)]\n"
        "for n in [0,-1]:\n    try: solve([],n)\n    except ValueError: pass\n    else: assert False",
    ),
    (
        "path",
        "Normalize an absolute POSIX path string without filesystem access. Collapse repeated "
        "slashes, discard '.' and apply '..' without moving above root. "
        "Use one leading slash and no trailing slash except at root.",
        "def solve(path):\n    return path.rstrip('/')\n",
        "assert solve('/a/../b//./c/')=='/b/c'",
        "assert solve('//../../a/../')=='/'\nassert solve('/')=='/'\n"
        "assert solve('/..x/x../.a')=='/..x/x../.a'\nassert solve('//a/./b/../../x')=='/x'",
    ),
    (
        "shares",
        "Split a nonnegative integer number of cents between a positive number of people. "
        "Return a list of integer shares with the exact sum. Make the shares as even as "
        "possible, giving extra cents to the first people.",
        "def solve(cents, people):\n    return [cents // people] * people\n",
        "assert solve(11,4)==[3,3,3,2]",
        "assert solve(1,4)==[1,0,0,0]\nassert solve(0,3)==[0,0,0]\n"
        "v=solve(10**22+2,7)\nassert len(v)==7 and sum(v)==10**22+2\n"
        "assert all(type(x) is int for x in v) and max(v)-min(v)<=1 and v==sorted(v,reverse=True)",
    ),
    (
        "latest",
        "For (key, timestamp, value) triples, keep the value with the greatest timestamp "
        "for each key. Later records win ties. Return (key, value) pairs as a list in "
        "order of first appearance of each key. Do not mutate input.",
        "def solve(records):\n    return [(k,v) for k,t,v in records]\n",
        "assert solve([('x',2,'a'),('x',1,'b')])==[('x','a')]",
        "a=[('b',-3,1),('a',0,0),('c',4,False),('b',-3,None),('a',-5,2)]\nb=a.copy()\n"
        "assert solve(a)==[('b',None),('a',0),('c',False)] and a==b\n"
        "assert solve([])==[] and solve([('a',1,0),('a',2,1)])==[('a',1)]",
    ),
    (
        "slug",
        "Return a lowercase ASCII slug. Keep only ASCII letters and digits. Replace each "
        "nonempty run of other characters with one hyphen and trim exterior hyphens. "
        "Do not transliterate non-ASCII letters.",
        "def solve(text):\n    return text.lower().replace(' ', '-')\n",
        "assert solve('  Big__Idea! ')=='big-idea'",
        "assert solve('2026💫X_3')=='2026-x-3'\nassert solve('Bébé déjà')=='b-b-d-j'\n"
        "assert solve('...')==solve('')==''\nassert solve('ABC42')=='abc42'",
    ),
    (
        "window",
        "Return the sum of each consecutive length-k window as a list. The input is a list "
        "of signed integers. Return [] for invalid sizes. Use linear time, without changing the input.",
        "def solve(nums,k):\n    return [sum(nums[:k])]\n",
        "assert solve([1,2,3,4],2)==[3,5,7]",
        "a=[2,-3,7,9]\nb=a.copy()\nassert solve(a,3)==[6,13] and a==b\n"
        "assert solve(a,0)==solve([],1)==solve(a,-1)==solve(a,8)==[]\n"
        "assert solve(a,1)==a and solve(a,4)==[15]\n"
        "assert solve([1]*5000,3200)==[3200]*1801",
    ),
]

# These are used only by the offline fixture validation below.
REFERENCES = {
    "chunks": "    if n<=0: raise ValueError\n    a=list(items)\n"
              "    return [tuple(a[i:i+n]) for i in range(0,len(a),n)]",
    "path": "    parts=[]\n    for s in path.split('/'):\n        if s=='..':\n"
            "            if parts: parts.pop()\n        elif s and s!='.':parts.append(s)\n"
            "    return '/'+ '/'.join(parts)",
    "shares": "    q,r=divmod(cents,people)\n    return [q+1]*r+[q]*(people-r)",
    "latest": "    d={}\n    for k,t,v in records:\n        if k not in d or t>=d[k][0]:d[k]=(t,v)\n"
              "    return [(k,item[1]) for k,item in d.items()]",
    "slug": "    import re\n    return re.sub('[^A-Za-z0-9]+','-',text).lower().strip('-')",
    "window": "    if not 0<k<=len(nums):return []\n    out=[sum(nums[:k])]\n"
              "    for i in range(k,len(nums)):out.append(out[-1]-nums[i-k]+nums[i])\n    return out",
}


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path
    from compare import CLI
    from local_workers import grade

    parser = argparse.ArgumentParser(description="Check the negative and positive fixture controls offline")
    parser.add_argument("--cli", type=Path, default=CLI)
    cli = parser.parse_args().cli.resolve(strict=True)
    flags = ["--file", "solution.py", "--test", "checks.py"]
    for name, _, source, visible, hidden in VALIDATION:
        tests = "from solution import solve\n" + visible + "\n"
        bad = grade(cli, source, tests, flags)
        good = grade(cli, source.splitlines()[0] + "\n" + REFERENCES[name] + "\n",
                     tests + hidden + "\n", flags)
        if bad.returncode == 0 or "Failed checks.py" not in bad.stderr or good.returncode:
            raise RuntimeError(name + ": invalid fixture")
        print(json.dumps(dict(fixture=name, negative="failed", reference="passed")))
