import json, sys
sys.path.insert(0,'.')
from server import clean_invoice
raw=[
 {"memoNo":4829,"date":"2026-12-27","name":"OnnoRokom Web Service","cell":"","address":"","items":[
  {"code":"183","name":"HSC MCQ Math 2nd","qty":20,"rate":338},
  {"code":"184","name":"HSC MCQ Math 1st","qty":20,"rate":338},
  {"code":"188","name":"HSC MCQ Chemistry 2nd","qty":20,"rate":338},
  {"code":"191","name":"HSC MCQ Physics 2nd","qty":20,"rate":338},
  {"code":"195","name":"Book 195","qty":17,"rate":584.5},
  {"code":"254","name":"SSC Business","qty":9,"rate":649.5},
  {"code":"255","name":"HSC MCQ Physics","qty":20,"rate":338},
  {"code":"192","name":"Book 192","qty":14,"rate":584.5}]},
 {"memoNo":4830,"date":"2026-12-28","name":"OnnoRokom Web Service","cell":"","address":"","items":[
  {"code":"060","name":"Eng Math","qty":1,"rate":455},
  {"code":"435","name":"Bangla 2nd Paper","qty":239,"rate":221},
  {"code":"700","name":"SUST Highlight","qty":3,"rate":149},
  {"code":"176","name":"SSC MCQ Physics","qty":3,"rate":357},
  {"code":"177","name":"SSC MCQ H. Math","qty":1,"rate":357},
  {"code":"183","name":"HSC MCQ Biology 2","qty":2,"rate":338},
  {"code":"617","name":"HSC Biology Bundle","qty":4,"rate":676},
  {"code":"621","name":"SSC MCQ Bundle","qty":10,"rate":1787}]},
 {"memoNo":4831,"date":"2026-12-28","name":"Nupur Book Center","cell":"","address":"","items":[
  {"code":"","name":"Bangla 2nd Paper","qty":100,"rate":221}]}]
invs=[]
for i,r in enumerate(raw):
    inv=clean_invoice(r, existing_id=f"seed{4829+i}")
    invs.append(inv); print(inv["memoNo"], inv["totalQty"], inv["total"], inv["inWords"])
json.dump({"invoices":invs}, open("data.json","w"), ensure_ascii=False, indent=1)
