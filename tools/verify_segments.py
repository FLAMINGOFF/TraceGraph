from pathlib import Path
import subprocess,sys,json,tempfile
bin=Path(sys.argv[1] if len(sys.argv)>1 else "native/segments/target/release/tg-segments").resolve()
with tempfile.TemporaryDirectory() as home:
 h=Path(home)
 def run(mode,base,*args,stdin=b"",ok=True):
    p=subprocess.run([bin,mode,h/base,*map(str,args)],input=stdin,capture_output=True)
    assert (p.returncode==0)==ok,(p.stderr,mode)
    return json.loads(p.stdout) if ok else None
 def row(i,op):
    return (json.dumps(dict(id=f"E{i}",t=i,actor="worker",host="h",op=op,pid=1,object="a"))+"\n").encode()
 run("import","a",stdin=row(0,"replace"))
 run("append","b",h/"a",stdin=row(1,"read")+row(2,"partial")+row(3,"read"))
 assert run("trace","b",1,4,"strict")["ordinals"]==[0,1]
 assert run("trace","b",3,4,"strict")["ordinals"]==[3]
 assert run("trace","b",3,4)["ordinals"]==[0,1,2,3]
 assert run("record","b",1)["t"]==1
 assert run("verify","b")["verified"]==4
 run("import","bad",stdin=row(0,"read")+row(0,"replace"),ok=False)
 assert not (h/'bad').exists()
 (h/"b/shard-0000/1.idx").write_bytes(b'changed')
 run('verify','b',ok=False)
 print("PASS append, isolation, strict, original event, time validation and index tamper")
