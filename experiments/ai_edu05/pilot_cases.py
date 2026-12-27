"""20 new, AI-assisted development fixtures, never held-out or reviewed gold.
Each tuple: public requirements, source, defective expression, replacement, knowledge, hand-specified I/O.
Only bank() constructs local reference programs. No expected probe is provided to an agent.
"""

CASES = {
    "syntax": [
        ("统计一行中逗号分隔的非空字段个数，输出整数。",
         "parts=input().split(',')\ncount=0\nfor part in parts\n    count+=bool(part)\nprint(count)",
         "for part in parts","for part in parts:","syntax",[("a,b,",2),(",,",0),("x",1)]),
        ("读入一行小写单词，按首次出现的顺序去掉重复单词，以空格分隔输出。",
         "def unique(words):\n    return list(dict.fromkeys(words)]\nprint(*unique(input().split()))",
         "words)]","words))","syntax",[("red blue red","red blue"),("a","a"),("z a z a","z a")]),
        ("输入非负整数秒数，输出由冒号连接的分钟数和剩余秒数，不补零。",
         "seconds=int(input())\nm,s=divmod(seconds,60)\nprint(f'{m}:{s})",
         "print(f'{m}:{s})","print(f'{m}:{s}')","syntax",[("65","1:5"),("0","0:0"),("600","10:0")]),
        ("输入一行以斜杠分隔的三个整数，输出三者的中位数。",
         "raw=input()\na,b,c = sorted(int(t) for t in raw.split('/'))\nif a <= b <= c:\nprint(b)",
         "print(b)","    print(b)","syntax",[("2/8/4",4),("1/1/3",1),("-9/4/2",2)]),
        ("输入一行空格分隔的英文单词，输出每个单词的首字母，拼接为一个字符串。",
         "words=input().split()\ninitials = [w[0] for w of words]\nprint(''.join(initials))",
         "for w of words","for w in words","syntax",[("sun and ice","sai"),("a","a"),("red car","rc")]),
    ],
    "logic": [
        ("输入总价与折扣金额，均为整数，输出扣除折扣后的金额，最低为零。",
         "cost,off=map(int,input().split())\nnet=cost+off\nprint(max(0,net))",
         "cost+off","cost-off","arithmetic",[("19 2",17),("2 6",0),("0 0",0)]),
        ("输入两个0或1，分别表示打开门禁、有证件。两者同时满足输出 ALLOW，否则 DENY。",
         "gate,card=input().split()\nallowed=gate=='1' or card=='1'\nprint('ALLOW' if allowed else 'DENY')",
         " or "," and ","boolean",[("1 1","ALLOW"),("0 1","DENY"),("1 0","DENY")]),
        ("输入一行若干整数，输出其中绝对值的最大值。",
         "def peak(data):\n    return min(abs(n) for n in data)\nprint(peak(map(int,input().split())))",
         "min(","max(","aggregation",[("-9 2 0",9),("8",8),("-3 -6",6)]),
        ("读入单行由大小写字母组成的字符串，输出有多少种不同的小写字母，忽略大小写。",
         "text=input().lower()\nletters=list(text)\nanswer=len(letters)\nprint(answer)",
         "len(letters)","len(set(letters))","sets",[("aaB",2),("Z",1),("cCaAbB",3)]),
        ("输入一行空格分隔的整数列表，输出连续相等元素压缩后的列表，空格分隔，保留非相邻重复。",
         "nums=list(map(int,input().split()))\nout=[]\nfor x in nums:\n    if x not in out:\n        out.append(x)\nprint(*out)",
         "if x not in out:","if not out or x!=out[-1]:","sequences",[("1 1 2 1","1 2 1"),("3 3","3"),("4 4 5 4 5","4 5 4 5")]),
    ],
    "boundary": [
        ("输入温度整数序列，统计温度不高于零的天数并输出。",
         "temperatures=map(int,input().split())\ncold=[v for v in temperatures if v<0]\nprint(len(cold))",
         "v<0","v<=0","comparison",[("0",1),("-2 0 1",2),("4 6",0)]),
        ("读入正整数 n，输出从1到n的所有奇数的平方和，含n。",
         "n=int(input())\nacc=0\nfor j in range(1,n,2):\n    acc+=j**2\nprint(acc)",
         "range(1,n,2)","range(1,n+1,2)","iteration",[("1",1),("4",10),("5",35)]),
        ("输入一行以冒号分隔的产品代码，输出最后三个字段，仍用冒号分隔，输入至少三段。",
         "def suffix(s):\n    fields=s.split(':')\n    return ':'.join(fields[-2:])\nprint(suffix(input()))",
         "fields[-2:]","fields[-3:]","sequences",[("a:b:c","a:b:c"),("u:v:w:x","v:w:x"),("a::c:d",":c:d")]),
        ("输入整数成绩，用二分法查找首个不小于成绩的等级上界下标。上界为30、60、90，不存在输出3。",
         "points=int(input())\nbounds=[30,60,90]\nlo,hi=0,len(bounds)\nwhile lo<hi:\n    mid=(lo+hi)//2\n    if bounds[mid]<=points:\n        lo=mid+1\n    else:\n        hi=mid\nprint(lo)",
         "bounds[mid]<=points","bounds[mid]<points","comparison",[("30",0),("60",1),("95",3),("54",1)]),
        ("读入一行非空字符，计算相邻字符不同的次数，输出整数。",
         "s=input()\nchanges=0\nfor k in range(1,len(s)-1):\n    if s[k]!=s[k-1]:\n        changes+=1\nprint(changes)",
         "range(1,len(s)-1)","range(1,len(s))","iteration",[("a",0),("ab",1),("aaabbc",2)]),
    ],
    "runtime": [
        ("第一行输入非负整数份数，第二行输入单份价格整数，输出总价再加固定包装费2元。",
         "copies=input()\nprice=int(input())\nsubtotal=copies*price\nprint(subtotal+2)",
         "copies=input()","copies=int(input())","types",[("3\n4",14),("0\n2",2),("2\n0",2)]),
        ("输入一行单词，从字典取每个单词的积分，red 为3，blue 为5，未知单词为0，输出总分。",
         "points={'red':3,'blue':5}\nwords=input().split()\nprint(sum(points[w] for w in words))",
         "points[w]","points.get(w,0)","mappings",[("red xx",3),("xx yy",0),("blue red",8)]),
        ("输入非空的整数序列，输出最后一个整数与第一个整数的差。",
         "items=[int(x) for x in input().split()]\nend=items[len(items)]\nprint(end-items[0])",
         "items[len(items)]","items[-1]","sequences",[("3 4 8",5),("-1",0),("7 0",-7)]),
        ("输入非负整数，输出其十进制表示的各位数字之和。",
         "def digits(n):\n    return sum(int(c) for c in n)\nvalue=int(input())\nprint(digits(value))",
         "for c in n","for c in str(n)","types",[("101",2),("0",0),("89",17)]),
        ("输入票数和人数。人数为零输出0，否则输出每人可均分的整张票数。输入均为非负整数。",
         "tickets,people=map(int,input().split())\nshare=tickets//people\nprint(share)",
         "tickets//people","tickets//people if people else 0","exceptions",[("7 0",0),("9 2",4),("0 0",0)]),
    ]
}


def bank():
    result=[]
    for kind, items in CASES.items():
        for task, code, old, new, topic, cases in items:
            assert code.count(old)==1 and old!=new
            line=code[:code.index(old)].count("\n")+1
            result.append((task,code,code.replace(old,new),kind,line,topic,cases))
    # Interleave categories without putting a category name in the public id.
    surfaces,grades=[],{}
    for index in range(20):
        task,source,reference,kind,line,topic,cases=result[5*(index%4)+index//4]
        key=f"practice-{index+1:02d}"
        surfaces.append(dict(id=key,title="独立开发练习",statement=task,source=source,
                             input_spec="按题面从标准输入读取",output_spec="按题面输出一行"))
        grades[key]=dict(reference=reference,annotation=dict(kind=kind,lines=[line],knowledge=[topic]),
                         cases=[dict(id=f"p{i}",stdin=x+"\n",stdout=str(y)+"\n") for i,(x,y) in enumerate(cases,1)])
    return surfaces,grades
