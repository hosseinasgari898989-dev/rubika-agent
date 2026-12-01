import re
GLOSSARY = {"Mob Entertainment":"ماب انترتینمنت","Huggy Wuggy":"هاگی واگی","Kissy Missy":"کیسی میسی","Mommy Long Legs":"مامی لانگ لگز","CatNap":"کت‌نپ","DogDay":"داگ‌دی","Bobby Bearhug":"بابی بیرهاگ","Chum":"چام"}
def glossary_block(source):
    rows=[f"- {en} -> {fa}" for en,fa in GLOSSARY.items() if re.search(r"(?<![A-Za-z])"+re.escape(en)+r"(?![A-Za-z])",source,re.IGNORECASE)]
    return "\n".join(rows)
def names_ok(source,translated):
    for en,fa in GLOSSARY.items():
        if re.search(r"(?<![A-Za-z])"+re.escape(en)+r"(?![A-Za-z])",source,re.IGNORECASE):
            if fa not in translated and en.casefold() not in translated.casefold(): return False
    return True
