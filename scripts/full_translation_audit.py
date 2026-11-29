"""Read-only inventory and fail-closed, fingerprinted translation review gate."""
import argparse, hashlib, json, re, struct, zipfile, gzip, io, zlib
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from mc_zh_tw_translator.translator import CTE2QuestTranslator, PATCHOULI_SKIP_FIELDS, book_text_path
from opencc import OpenCC
from mc_zh_tw_translator.class_text import proven_strings, plain_strings, config_tooltips, developer_strings, JarFlow
from mc_zh_tw_translator import embedded_text
from mc_zh_tw_translator import quest_lang

HAN=re.compile('[\u3400-\u9fff]'); LATIN=re.compile('[A-Za-z]{3,}')
# FTB Quests keeps quest text in config/ftbquests/quests/lang/<locale>.snbt (see quest_lang).
# Konkrete 1.8.0 (FancyMenu's library) reads config/konkrete/locals/<language>.local, the game's language first and
# en_us when that file is missing (Locals.localize), so a zh_tw.local beside the English is shown.
LANG=re.compile(r'^(.*?/lang/)(en_us|zh_tw|zh_cn)\.(json|lang)$|^(.*?/ftbquests/quests/lang/)(en_us|zh_tw|zh_cn)\.(snbt)$'
                r'|^(.*?/konkrete/locals/)(en_us|zh_tw|zh_cn)\.(local)$',re.I)

def lang_table(text,name=''):
    """{key: text} of a .lang file. A shader pack's (shaders/lang/en_US.lang) is a Java properties file that Iris and
    Oculus load with Properties.load: spaces around the = and indented or "!" comments are allowed there
    (Photon: "profile.low                            = §e低")."""
    # Konkrete's .local files write "key = value" and its reader drops the spaces around the "=" too.
    shader=bool(SHADER_LANG.search(name.replace('\\','/'))) or name.lower().endswith('.local');out={}
    for line in text.splitlines():
        s=line.lstrip() if shader else line
        if '=' not in s or s.startswith('#') or (shader and s.startswith('!')):continue
        k,v=s.split('=',1)
        if shader:k,v=k.strip(),v.strip()
        out[k]=v
    return out

def lang_parts(m):
    """(folder, language, extension) of a LANG match, whichever of its two forms matched."""
    return (m[1],m[2],m[3]) if m[1] is not None else (m[4],m[5],m[6]) if m[4] is not None else (m[7],m[8],m[9])
# codex/: Saint's Dragons' Draconic Codex pages (assets/saintsdragons/codex/<language>/ecology/*.txt), read in the game's
# language with en_us as the fallback (CodexEcologyPanel asks LanguageManager.getSelected).
BOOK=re.compile(r'/(?:patchouli_books|books?|guidebook|codex)/',re.I)
# One-language text files read through the resource manager, so a resource pack's copy replaces them (checked in each
# mod's program, Elemental Awakening 2026-10-05). Ice and Fire's splashes.txt is not one: IceAndFireMainMenu reads it from
# GitHub, else from its own jar by getResourceAsStream, which no resource pack reaches (KEEP_ENGLISH_FORMATS).
RESOURCE_TEXTS={
    'assets/fancytoasts/splashes.txt',               # Fancy Toasts 1.4.6 SplashManager.readSplashes: ResourceManager.getResource
    'assets/mutantmore/texts/mutantmore_splashes.txt',  # Mutant More SplashManagerMixin: ResourceManager.openAsReader
    'assets/minecraft/texts/end.txt',                # the win screen's poem (WinScreen reads minecraft:texts/end.txt); Alex's Caves ships its own
}
INLINE_ASSETS=re.compile(r'(?:^|/)assets/(?:chronodawn/chronicle|foxablazeaqzl_wiki/wiki)/.+\.json$')
BESTIARY=re.compile(r'(?:^|/)assets/[^/]+/lang/bestiary/en_us_0/[^/]+\.txt$')
DISPLAY={'name','Name','text','title','subtitle','description','landing_text','header','customTooltips','displayName','tooltip','label','message','lore','Lore'}
# Folders of loose files the game reads player text from (mods and other archives are scanned on their own).
# scripts/ holds CraftTweaker's ZenScript (.zs): tooltips and names written straight into the script.
LOOSE_FOLDERS=('kubejs','config','defaultconfigs','patchouli_books','datapacks','resourcepacks','vaultpatcher','hotai',
               'immersive_furniture','scripts')
# Content packs a mod loads as resource packs: TACZ gun packs (GunPackLoader is a RepositorySource) and Touhou
# Little Maid custom packs (LanguageLoader reads assets/<ns>/lang/<code>.json). Only their language files and
# books are text; their other JSON is game data naming language keys.
CONTENT_PACK_FOLDERS=('tacz','tlm_custom_pack')
SHADER_LANG=re.compile(r'(?:^|/)shaders/lang/[^/]+\.lang$',re.I)
# Top-level folders holding no text the game shows from a file of their own: left out of the unscanned sweep.
# data/ is what mods write while the game runs (Collective rebuilds data/serilum/translations at every start).
NOT_PLAYER_TEXT={'mods','saves','data','logs','crash-reports','screenshots','backups','cache','shaderpacks','.mixin.out','natives',
                 'libraries','versions','assets','modernfix','lightspeed-cache','customskinloader','journeymap','xaero',
                 'xaerominimap','xaeroworldmap','schematics','.cache','.fabric','.idea','local','dlc','output','downloads'}
TEXT_CONFIG_SUFFIXES={'.js','.zs','.json','.snbt','.toml','.txt','.local','.lang','.cfg','.yaml','.yml','.xml','.csv','.properties','.ini','.conf','.data','.cache'}
CC=OpenCC('s2twp')

def decode(b):
    return b.decode('utf-16' if b.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig')

def mutf8(b):
    """Text of an NBT string, which Java writes as Modified UTF-8: an emoji is two 3-byte surrogate halves and NUL is
    C0 80 (Mega Showdown's observatory.nbt failed as UTF-8). A lone half becomes U+FFFD."""
    try:return b.decode('utf-8')
    except UnicodeDecodeError:pass
    s=b.replace(bytes([0xc0,0x80]),bytes([0])).decode('utf-8','surrogatepass')
    return s.encode('utf-16-le','surrogatepass').decode('utf-16-le','replace')

def gunzip(data):
    """Gzipped NBT as the game reads it. Some files lack the gzip trailer although the stream is whole (Oh The Biomes
    We've Gone 1.5.11, Dungeons Arise 2.1.58: 211 structures in VEFV2.7.1); the game's NbtIo stops once the NBT ends,
    so it reads them, and so do we. The NBT parse still fails if the content itself is cut short."""
    try:return gzip.decompress(data)
    except EOFError:return zlib.decompressobj(31).decompress(data)


def parse_binary_nbt(data):
    """Read configuration NBT without changing numeric types or writing it back."""
    if data.startswith(b'\x1f\x8b'):data=gunzip(data)
    f=io.BytesIO(data)
    def number(fmt):return struct.unpack('>'+fmt,f.read(struct.calcsize('>'+fmt)))[0]
    def string():return mutf8(f.read(number('H')))
    def value(tag):
        if tag in (1,2,3,4,5,6):return number({1:'b',2:'h',3:'i',4:'q',5:'f',6:'d'}[tag])
        if tag==8:return string()
        if tag==9:
            kind,count=number('B'),number('i')
            if not 0<=count<=len(data):raise ValueError('invalid NBT list length')
            return [value(kind) for _ in range(count)]
        if tag==10:
            result={}
            while True:
                kind=number('B')
                if not kind:return result
                key=string();result[key]=value(kind)
        if tag in (7,11,12):
            count=number('i')
            if not 0<=count<=len(data):raise ValueError('invalid NBT array length')
            return [number({7:'b',11:'i',12:'q'}[tag]) for _ in range(count)]
        raise ValueError('unsupported NBT tag '+str(tag))
    tag=number('B');string();result=value(tag)
    if f.read():raise ValueError('trailing bytes in NBT')
    return result

def rewrite_binary_nbt(data,replacements):
    """Replace selected TAG_String values by their exact NBT paths.

    ``replacements`` maps tuple paths to ``(expected, new)``. The stream is copied tag for tag, so numeric
    values, arrays, keys, list types and their byte representation stay untouched. Every requested path must
    exist once and still contain the value seen by the scan; otherwise the write fails closed.
    """
    compressed=data.startswith(b'\x1f\x8b');raw=gunzip(data) if compressed else data
    f=io.BytesIO(raw);found=set()
    def take(n):
        value=f.read(n)
        if len(value)!=n:raise ValueError('truncated NBT')
        return value
    def number(fmt):
        value=take(struct.calcsize('>'+fmt));return value,struct.unpack('>'+fmt,value)[0]
    def string_bytes():
        head,size=number('H');return head+take(size)
    def value(tag,path):
        if tag in (1,2,3,4,5,6):return take({1:1,2:2,3:4,4:8,5:4,6:8}[tag])
        if tag==8:
            encoded=string_bytes();old=mutf8(encoded[2:])
            replacement=replacements.get(path)
            if replacement is None:return encoded
            if path in found or old!=replacement[0]:raise ValueError('NBT string changed since scan: '+json.dumps(path,ensure_ascii=False))
            new=replacement[1].encode('utf-8')
            if len(new)>65535:raise ValueError('NBT string is longer than 65535 bytes')
            found.add(path);return struct.pack('>H',len(new))+new
        if tag==9:
            head=take(1);count_raw,count=number('i')
            if not 0<=count<=len(raw):raise ValueError('invalid NBT list length')
            return head+count_raw+b''.join(value(head[0],path+(i,)) for i in range(count))
        if tag==10:
            out=b''
            while True:
                kind=take(1);out+=kind
                if kind==b'\0':return out
                name=string_bytes();key=mutf8(name[2:])
                out+=name+value(kind[0],path+(key,))
        if tag in (7,11,12):
            head,count=number('i')
            if not 0<=count<=len(raw):raise ValueError('invalid NBT array length')
            return head+take(count*{7:1,11:4,12:8}[tag])
        raise ValueError('unsupported NBT tag '+str(tag))
    tag=take(1);name=string_bytes();rewritten=tag+name+value(tag[0],())
    if f.read():raise ValueError('trailing bytes in NBT')
    missing=set(replacements)-found
    if missing:raise ValueError('NBT strings not found: '+json.dumps(sorted(missing,key=str),ensure_ascii=False))
    return gzip.compress(rewritten,mtime=0) if compressed and rewritten!=raw else data if rewritten==raw else rewritten

def parse(b):
    s=CTE2QuestTranslator._strip_json_comments(decode(b))
    s=re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',lambda m:m[0] if m[0].startswith('"') else '',s)
    return mend_surrogates(json.loads(s,strict=False))

LONE_SURROGATE=re.compile('[\ud800-\udfff]')

# Text files where a string is written in quotes: JSON and SNBT take JSON escapes, TOML/TXT lines are kept raw.
QUOTED=re.compile(r'"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27')
DOUBLE_QUOTED=re.compile(r'"(?:\\.|[^"\\])*"')
# A KubeJS template literal on one line: `§9近战伤害 +${group.bonus}%` (Elemental Awakening food_effects.js). Only plain
# ${name.field} insertions count; one with quotes or braces of its own is code that may compare words.
TEMPLATE=re.compile(r'`(?:\\.|[^`\\$\n]|\$(?!\{)|\$\{[\w.\[\]() +\-*/]*\})*`')

SCRIPT_SUFFIXES=('.js','.zs')
# Chinese that reads as a sentence rather than a name (geometry.四叶十字, a bone called 头发): punctuation, or a long run.
SENTENCE=re.compile(r'[，。！？；：、]|^(?=(?:[^.()_/\=]*[\u3400-\u9fff]){8})[^.()_/\=]*$')
NOT_TEXT_FIELD=re.compile(r'(?i)author|credit|identifier|uuid|bone|(?:^|_)id$')
# Formats whose strings string_literals can find and the writer can put back byte for byte.
UNVERIFIED_SUFFIXES=('.json','.snbt','.toml','.txt','.yaml','.yml','.cfg','.properties','.js','.zs')

def other_language(n):
    """A path naming another language (zh_cn/, ja-JP.json): its Chinese is that language, not something to convert."""
    parts=PurePosixPath(n).parts
    return any(re.fullmatch(r'[a-z]{2,3}[_-][a-z]{2,4}',part,re.I) and part.casefold().replace('-','_')!='zh_tw'
               for part in parts[:-1]+(PurePosixPath(n).stem,))

def foreign_file(n):
    """A file in a language other than English or Chinese (de_de.local, ja-JP.json): its words are neither the
    original to translate nor Chinese to convert."""
    m=re.fullmatch(r'([a-z]{2,3})[_-]([a-z]{2,4})',PurePosixPath(n).stem,re.I)
    return bool(m) and m[1].casefold() not in ('en','zh')

# FancyMenu layouts (title and pause screen buttons): "label = 開始遊戲" lines, the text shown as written.
FANCYMENU=re.compile(r'(?:^|/)config/fancymenu/customization/[^/]+\.txt$',re.I)
FANCYMENU_TEXT={'label','hoverlabel','description','source','tooltip','text','title'}
ASSIGNED=re.compile(r'^(\s*)([^=#!\s][^=]*?)\s*=\s*(.*?)\s*$')

def assigned_values(text,fields=None):
    """string_literals' form for "name = value" lines with no quotes (.properties, FancyMenu): each value whose
    name is in `fields` (any name when None). The value's own span is its literal."""
    offset=0
    for lineno,line in enumerate(text.splitlines(True),1):
        body=line.rstrip('\r\n');m=ASSIGNED.match(body)
        if m and not body.lstrip().startswith(('#','!')) and m[3] and (fields is None or m[2].strip() in fields):
            yield lineno,0,m[3],False,offset+m.start(3),offset+m.end(3)
        offset+=len(line)

def plain_text(text):
    """A .txt whose Chinese lines hold no quotes: text shown as written, line by line (Tensura's welcome.txt, a
    Markdown note). Decided from the text itself, so the scan, the writer and the read-back always agree."""
    lines=[line for line in text.splitlines() if HAN.search(line)]
    # Chinese only in # lines is a settings file's comments (YSM's blacklist.txt), not a note to show.
    return (any(not line.lstrip().startswith('#') for line in lines)
            and not any(q in line for line in lines for q in '"\''))

def text_lines(text):
    """string_literals' form for a plain_text file: every line with Chinese, without its surrounding spaces.
    Headings (## ...) are shown too, so no line is taken for a comment."""
    offset=0
    for lineno,line in enumerate(text.splitlines(True),1):
        body=line.rstrip('\r\n');value=body.strip()
        if HAN.search(value):
            start=offset+body.index(value);yield lineno,0,value,False,start,start+len(value)
        offset+=len(line)

def string_literals(text,suffix,path=''):
    """(line number, index on the line, value, is_key, start, end) of every quoted string, one line at a time.

    The scan, the writer and the read-back check all locate config and quest text with this, so a row's
    "line:index" key names the same string in all three. Keys (followed by : or =) are marked; comment lines
    are skipped. JSON/SNBT values are unescaped; TOML/TXT values are the raw text between the quotes, as the
    scan has always recorded them. Forge's old .cfg files write values without quotes (see cfg_values), as do
    .properties files and FancyMenu layouts (assigned_values; `path` names the file).
    """
    if FANCYMENU.search(path):
        yield from assigned_values(text,FANCYMENU_TEXT);return
    if suffix=='.properties':
        yield from assigned_values(text);return
    if suffix=='.txt' and plain_text(text):
        yield from text_lines(text);return
    if suffix=='.cfg':
        yield from cfg_values(text);return
    escaped=suffix in ('.json','.snbt','.json5');pattern=DOUBLE_QUOTED if escaped else QUOTED;offset=0
    script=suffix in SCRIPT_SUFFIXES;block=False
    for lineno,line in enumerate(text.splitlines(True),1):
        stripped=line.lstrip()
        # A script's /* ... */ comment lines are notes, not text; the whole line holding /* or */ is left out.
        if script and (block or stripped.startswith('/*')):
            block='*/' not in (stripped if block else stripped[2:])
            offset+=len(line);continue
        if not stripped.startswith(('//','#')):
            for i,m in enumerate(pattern.finditer(line)):
                literal=m[0]
                if escaped:
                    try:value=json.loads(literal,strict=False)
                    except ValueError:continue
                else:value=literal[1:-1]
                is_key=line[m.end():].lstrip().startswith((':','='))
                # In a script, cond ? '是' : '否' is text; a key starts the line or follows { or ,
                if is_key and script:is_key=line[:m.start()].rstrip()[-1:] in ('','{',',')
                yield lineno,i,value,is_key,offset+m.start(),offset+m.end()
            if suffix=='.js':
                # Numbered after the quoted strings (from 1000), so the keys of rows found before stay the same.
                spans=[m.span() for m in pattern.finditer(line)]
                for j,m in enumerate(TEMPLATE.finditer(line)):
                    if any(a<m.end() and m.start()<b for a,b in spans):continue
                    yield lineno,1000+j,m[0][1:-1],False,offset+m.start(),offset+m.end()
        offset+=len(line)

# Files that describe a pack rather than hold game text, and tool caches (JEI's sort order and lookup history).
NOT_TEXT_FILE=re.compile(r'(?i)(?:^|/)(?:readme|changelog|change_log|update_?log|licen[cs]e|credits?|notice)[^/]*$|^config/jei/|(?:^|/)\.idea/')

def unsupported_sample(n,text,root,strict=False):
    """A line of what may be player text in a file no reader produced a row for, or None.

    Any line with Chinese counts, and, unless strict, a line naming a display field (title = ..., shop: ...).
    Strict (content packs, folders no reader covers) keeps to what is surely text: in JSON only display fields
    (a model's bone names or an author list are not shown as text), and a language file only in English or
    Simplified Chinese where its folder has no zh_tw. Another language's file is never listed."""
    m=re.search(r'/lang/([^/]+)\.(?:json|lang)$',n,re.I)
    if NOT_TEXT_FILE.search(n) or (m and m[1].casefold() not in ('en_us','zh_cn')):return None
    if m:
        if not strict:return None
        folder=root/n.rsplit('/',1)[0]
        if any((folder/name).exists() for name in ('zh_tw.json','zh_tw.lang')):return None
        return next((line.strip() for line in text.splitlines() if LATIN.search(line) or HAN.search(line)),None)
    if strict and n.lower().endswith('.json'):
        try:data=parse(text.encode('utf-8'))
        except ValueError:data=None
        if data is not None:return next((v for _,field,v in leaves(data) if field in DISPLAY and HAN.search(v)),None)
    if n.lower().endswith(('.js','.zs','.json','.json5')):
        text=re.sub(r'/\*.*?\*/',' ',text,flags=re.S)  # block comments (string contents are already blanked)
        text=re.sub(r'(?m)(?<![:"\'])//.*$','',text)
    lines=[line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(('#','//','--','*','/*'))]
    sample=next((line for line in lines if HAN.search(line)),None)
    # A script's English strings are read string by string already; a code line such as "let name = getModifierName(…)"
    # naming a field is not text (Elemental Awakening SuitEvent.js).
    if sample is None and not strict and not n.lower().endswith(('.js','.zs')):
        sample=next((line for line in lines if re.search(
            r'(?i)\b(?:title|name|description|label|tooltip|message|category|shop|store|market|vendor|trade)\b\s*[:=].*[A-Za-z]',line)),None)
    return sample

CFG_SETTING=re.compile(r'\s*[A-Za-z]:(?:"[^"]*"|[^=<]*?)=(.*)$')

def cfg_values(text):
    """The values of a Forge 1.12-style .cfg file (Apotheosis's names.cfg) in string_literals' form: S:name=value
    gives its value; a list, from "S:name <" to ">", gives each line between. Values carry no quotes, so the
    value's own span is its literal."""
    offset=0;in_list=False
    for lineno,line in enumerate(text.splitlines(True),1):
        body=line.rstrip('\r\n');s=body.strip();start=None
        if s and not s.startswith('#'):
            if in_list:
                if s=='>':in_list=False
                else:start=body.index(s);value=s
            elif s.endswith('<'):in_list=True
            else:
                m=CFG_SETTING.match(body)
                if m and m[1].strip():value=m[1].strip();start=body.index(value,m.start(1))
        if start is not None:yield lineno,0,value,False,offset+start,offset+start+len(value)
        offset+=len(line)

def own_font_without_chinese(names,read):
    """A font a mod draws its screens with by itself (Elementa/UniversalCraft: fonts/<name>.json listing its glyphs
    and an atlas; Essential uses it) never falls back to the game's fonts, so Chinese shows as boxes (□) when none of
    its fonts has Chinese glyphs. Returns the font file then, else ''."""
    found=''
    for n in sorted(names):
        if not re.fullmatch(r'fonts/[^/]+\.json',n):continue
        try:data=json.loads(read(n))
        except (ValueError,KeyError,OSError,UnicodeError):continue
        if not isinstance(data,dict) or 'atlas' not in data or not isinstance(data.get('glyphs'),list):continue
        if any(isinstance(g,dict) and isinstance(g.get('unicode'),int) and g['unicode']>=0x2E80 for g in data['glyphs']):return ''
        found=found or n
    return found


MIXIN=b'Lorg/spongepowered/asm/mixin/Mixin;'
CLASS_REF=re.compile(r'L([A-Za-z_$][\w$/]*);')
CLASS_NAME=re.compile(r'[A-Za-z_$][\w$]*(?:[./][\w$]+)+')

def mixin_targets(raw):
    """Every class a Mixin class names, as internal names (a/b/C). @Mixin(Foo.class) is a type in the class
    file and @Mixin(targets="a.b.C") a string; both are caught, along with types it merely mentions.

    A Mixin can look for an exact string in its target (@ModifyConstant(stringValue=...)): The Foll's
    RevelationFix replaces one GoetyRevelation config comment, and the game stopped loading once that
    comment had been translated. Text in these classes is therefore never rewritten.
    """
    names=set()
    for text in utf8_constants(raw):
        names|=set(CLASS_REF.findall(text))  # types: LSample; (a/b/C) in annotations and descriptors
        if CLASS_NAME.fullmatch(text):names.add(text.replace('.','/'))  # @Mixin(targets="a.b.C"), class names
    return {n for n in names if not n.startswith(('java/','org/spongepowered/'))}

def mend_surrogates(value):
    """Half of an emoji written wrongly as \\uXXXX (seen: TravelOptics zh_cn "\\uD810E\\uDD87") cannot be saved
    as text, and failed the whole file. It becomes U+FFFD, which the format checks already refuse, so that one
    line falls back to another source while the rest of the file is used."""
    if isinstance(value,str):return LONE_SURROGATE.sub('�',value)
    if isinstance(value,dict):return {mend_surrogates(k):mend_surrogates(v) for k,v in value.items()}
    if isinstance(value,list):return [mend_surrogates(v) for v in value]
    return value

def leaves(value,path=(),field=''):
    if isinstance(value,dict):
        for k,v in value.items():yield from leaves(v,path+(k,),k)
    elif isinstance(value,list):
        for i,v in enumerate(value):yield from leaves(v,path+(i,),field)
    elif isinstance(value,str):yield path,field,value

# Text mods read from data packs and show as written, with no language key, and the fields that hold it. The game reads
# the topmost data pack's copy, so the translation is a data pack above the mods (desktop_jobs.DATA_PACK_FILE). Each
# format was checked in the mod's own program (docs/translation-reference.md):
# - Whispering Quests 3.2: tasks and chapters (QuestDataManager and ChapterDataManager are
#   SimpleJsonResourceReloadListeners, QuestScreen draws Component.literal).
# - Slime Throne Extras 2.0.9: st_quests "name", drawn in the prestige screens and the completion message
#   (stextras.quest.completed with the name as its argument), in the game's own font.
# - Monster Expansion 0.7.6: quest_data (QuestDataManager) and monsterology (MonsterologyDataManager), drawn by the
#   guidebook (GuidebookScreen) in the game's own font.
DATA_TEXT_FORMATS=[(re.compile(r'(?:^|/)data/[a-z0-9_.\-]+/whisperingquests/(?:tasks|chapters)/.+\.json$'),
                    {'title','short_description','description','text','pool_name','display_name'}),
                   (re.compile(r'(?:^|/)data/stextras/st_quests/.+\.json$'),{'name'}),
                   (re.compile(r'(?:^|/)data/monsterexpansion/quest_data/.+\.json$'),{'name','objective','description','display_name'}),
                   (re.compile(r'(?:^|/)data/monsterexpansion/monsterology/.+\.json$'),{'title','type','lore','fighting_tips'}),
                   # Immersive Paintings 0.6.13: the picker shows Component.literal(painting.name) (ImmersivePaintingScreen);
                   # PaintingsLoader lists the .png files and reads the .json of the same name from the top pack, so our
                   # data pack's copy names a painting the mod's own image still draws. "author" is a person's name, kept.
                   (re.compile(r'(?:^|/)data/immersive_paintings/paintings/.+\.json$'),{'name'})]
# Data files whose English sentences the mod hands to Component.translatable as the language key, so an entry keyed by
# the sentence in the translation resource pack shows the translation (Audit.data_keys):
# - Pixelmon 9.4.1 NPC presets: open_dialogue "title" and "message", open_paged_dialogue "pages"
#   (OpenDialogueInteractionResult / OpenPagedDialogueInteractionResult -> DialogueFactory.Builder.title/description,
#   both Component.translatable).
# - Cobblemon 1.7.3 dialogues (data/<mod>/dialogues/): a page's "lines" and an option's "text" given as plain strings
#   (DialogueTextAdapter: a JSON string becomes asTranslated, Component.translatable).
# - Apotheosis 7.4.3 minibosses: "name", set over the mob as Component.translatable(name) (ApothMiniboss).
# - Origins for Forge powers (apoli 2.9.0.8 PowerData.getName / getDescription: Component.translatable of the string),
#   the abilities listed under an origin ("Ender Affinity", "You gain a 350 % boost ..."). Their % is a percent sign:
#   TranslatableContents shows a text whose % is no %s / %1$s as written, so it is kept (shown_as_key(percent=True)),
#   and so is a line break ("... all your life .\nYou deal 30 percent ..."): the key is the whole string, breaks included.
# Text holding % is left out (translatable reads it as a format), and so is a language key or id itself
# (pixelmon.npc.dialogue.battle.trainer.wild).
DATA_KEY_SENTENCES=[(re.compile(r'(?:^|/)data/pixelmon/pixelmon/npc/.+\.json$'),{'title','message','pages'}),
                    (re.compile(r'(?:^|/)data/[a-z0-9_.\-]+/dialogues/.+\.json$'),{'lines','text'}),
                    (re.compile(r'(?:^|/)data/apotheosis/minibosses/.+\.json$'),{'/name'}),
                    (ORIGIN_POWERS:=re.compile(r'(?:^|/)data/[a-z0-9_.\-]+/powers/.+\.json$'),{'/name','/description'})]


def shown_as_key(text,percent=False):
    """Whether a string from DATA_KEY_SENTENCES is words a player reads, not a key or an id."""
    return bool(re.search(r'[A-Za-z]{2}',text) and not re.fullmatch(r'[a-z0-9_.:\-/]+',text.strip())
                and ('%' not in text if not percent else not re.search(r'%(?:\d+\$)?[A-Za-z%]',text))
                and ('\n' not in text or percent) and not re.search(r'\b(?:q|c|v|t)\.[a-z_]+',text))
DATA_TEXT=re.compile('|'.join(f'(?:{r.pattern})' for r,_ in DATA_TEXT_FORMATS))
DATA_TEXT_FIELDS=set().union(*(f for _,f in DATA_TEXT_FORMATS))  # every format's fields (older callers)


def data_text_fields(name):
    """The shown fields of a data file DATA_TEXT_FORMATS covers; empty for other files."""
    return next((fields for r,fields in DATA_TEXT_FORMATS if r.search('/'+name)),set())
# Any other data-pack JSON of a mod file: display fields with Chinese are listed as a format not supported yet.
DATA_JSON=re.compile(r'^data/([a-z0-9_.\-]+)/([a-z0-9_.\-]+)/.+\.json$')
# Biomes, structures, structure sets and dimensions a mod defines in its data. Their names are language keys made
# from the id (Util.makeDescriptionId: biome.<mod>.<path>), which many mods never write in any language file; the
# game and the compass mods then show the bare key or the id in English (Nature's Compass 1.11.2: I18n.get of
# "biome.<mod>.<path>"; Explorer's Compass 1.4.0: "structure.<mod>.<path>" and "dimension.<mod>.<path>", else the
# id title-cased). A missing key becomes a language row of its own, written into the translation resource pack.
REGISTRY_NAME=re.compile(r'(?:^|/)data/([a-z0-9_.\-]+)/(?:worldgen/(biome|structure|structure_set)|(dimension))/([a-z0-9_.\-/]+)\.json$')
# The game's own structures and structure sets (1.20 to 1.21), which the compass mods list by name.
VANILLA_STRUCTURES=('ancient_city','bastion_remnant','buried_treasure','desert_pyramid','end_city','fortress','igloo','jungle_pyramid',
                    'mansion','mineshaft','mineshaft_mesa','monument','nether_fossil','ocean_ruin_cold','ocean_ruin_warm','pillager_outpost',
                    'ruined_portal','ruined_portal_desert','ruined_portal_jungle','ruined_portal_mountain','ruined_portal_nether',
                    'ruined_portal_ocean','ruined_portal_swamp','shipwreck','shipwreck_beached','stronghold','swamp_hut','trail_ruins',
                    'trial_chambers','village_desert','village_plains','village_savanna','village_snowy','village_taiga',
                    'ancient_cities','buried_treasures','desert_pyramids','end_cities','igloos','jungle_temples','mineshafts',
                    'nether_complexes','nether_fossils','ocean_monuments','ocean_ruins','pillager_outposts','ruined_portals',
                    'shipwrecks','strongholds','swamp_huts','villages','woodland_mansions')
LOCALE=re.compile(r'[a-z]{2,3}_[a-z]{2,3}$')
# VaultPatcher's cache holds the mod classes it already patched from vaultpatcher/modules (ClassCache): output made
# from those modules at every start, never text of its own (desktop_jobs.vaultpatcher_cache clears it when a module changes).
NOT_READ=('config/ftbquests/quests-backup/','vaultpatcher/cache/')
# VaultPatcher modules: [header, {"target_class": [...], "pairs": [{"key": English in the class, "value": shown instead}]}].
VAULTPATCHER_MODULE=re.compile(r'vaultpatcher/modules/[^/]+\.json$',re.I)
CONFIG_SCREEN=b'net/neoforged/neoforge/client/gui/ConfigurationScreen'
LANG_KEY=re.compile(r'[A-Za-z0-9_.\-]+$')
NAMESPACE=re.compile(r'[a-z0-9_.\-]+$')

def declared_mods(z,names):
    """The mod ids a Forge/NeoForge mod file declares in its [[mods]] tables, in order."""
    import tomllib
    for t in ('META-INF/neoforge.mods.toml','META-INF/mods.toml'):
        if t in names:
            try:mods=tomllib.loads(z.read(t).decode('utf-8-sig')).get('mods',[])
            except (ValueError,UnicodeError):return []
            ids=[m.get('modId') for m in mods if isinstance(m,dict)]
            return [i for i in ids if isinstance(i,str) and NAMESPACE.match(i)] if all(isinstance(i,str) for i in ids) else []
    return []

def inline_languages(value,path=(),short=False):
    """(path, {locale: text}) for every object whose keys are all language codes and hold text, with
    English or Simplified Chinese among them: the same text written in several languages in one file.
    short: two-letter codes count too ({"en": …, "zh": …}, see INLINE_FIELDS)."""
    code=lambda k:isinstance(k,str) and (LOCALE.match(k) or (short and k in ('en','zh')))
    if isinstance(value,dict):
        if value and all(code(k) for k in value) and all(isinstance(v,str) for v in value.values())                 and any(k in value for k in (('en_us','zh_cn','en','zh') if short else ('en_us','zh_cn'))):
            yield list(path),value;return
        for k,v in value.items():yield from inline_languages(v,path+(k,),short)
    elif isinstance(value,list):
        for i,v in enumerate(value):yield from inline_languages(v,path+(i,),short)

# Files holding one text in several languages that a mod reads in the game's language, and the field the game shows
# in Traditional Chinese (desktop_jobs.reads_inline_zh_tw lists where writing is confirmed):
# - Ponderer scenes and Chrono Dawn's Chronicle look the language code up (zh_tw), falling back to English.
# - foxablazeaqzl_wiki 1.0.2.5 shows its zh_cn (or zh) text for every Chinese language code (FoxItemWikiData.languageKey:
#   startsWith "zh" -> zh_cn), so that field itself becomes Taiwan wording.
INLINE_FIELDS={'config/ponderer/scripts/':('zh_tw',),'assets/chronodawn/chronicle/':('zh_tw',),
               'assets/foxablazeaqzl_wiki/wiki/':('zh_cn','zh')}

def inline_field(source,node=None):
    """The field of an inline-language object the game shows for zh_tw (INLINE_FIELDS); zh_tw where unknown."""
    path=(source or '').split('!/')[-1]
    for prefix,fields in INLINE_FIELDS.items():
        if path.startswith(prefix):
            return next((f for f in fields if isinstance(node,dict) and f in node),fields[0])
    return 'zh_tw'

def at(value,path):
    try:
        for k in path:value=value[k]
        return value if isinstance(value,str) else None
    except (KeyError,IndexError,TypeError):return None

def placeholders(s):
    # %% is a literal, and indexed parameters may legally reorder arguments.
    found=Counter();pos=0
    for m in re.finditer(r'%%|%(?:(\d+)\$)?([-#+0,(]*\d*(?:\.\d+)?)?([sdif])',s):
        if m[0]=='%%':continue
        if not m[1]:pos+=1
        found[(int(m[1]) if m[1] else pos,m[3])]+=1
    return found

def fingerprint(row):
    return hashlib.sha256(json.dumps([row.get(k) for k in ('source','key','en','current','zh_cn')],ensure_ascii=False).encode()).hexdigest()

def utf8_constants(b):
    if b[:4]!=b'\xca\xfe\xba\xbe':return
    count=struct.unpack_from('>H',b,8)[0];i=1;pos=10
    sizes={3:4,4:4,5:8,6:8,7:2,8:2,9:4,10:4,11:4,12:4,15:3,16:2,17:4,18:4,19:2,20:2}
    while i<count:
        tag=b[pos];pos+=1
        if tag==1:
            size=struct.unpack_from('>H',b,pos)[0];pos+=2
            yield b[pos:pos+size].decode('utf-8',errors='replace');pos+=size
        else:
            if tag not in sizes:return
            pos+=sizes[tag]
            if tag in (5,6):i+=1
        i+=1

def exclude_tooltip_conflicts(rows):
    """A shared tooltip cannot represent different comments or replace an existing language entry."""
    existing=set(); groups=defaultdict(lambda: defaultdict(set)); lengths=defaultdict(set)
    for row in rows:
        jar,_,entry=row['source'].partition('!/')
        if row['kind']=='language' and entry.startswith('assets/'):
            resource=re.sub(r'/lang/(?:en_us|zh_cn|zh_tw)\.(?:json|lang)$','/lang/zh_tw.json',entry)
            existing.add((jar,row['key'],resource))
        for key,part,parts,resource in row.get('tooltips',[]):
            target=(jar,key,resource)
            groups[target][part].add(row['current']);lengths[target].add(parts)
    conflicts={target for target,lines in groups.items() if len(lengths[target])!=1 or any(len(values)!=1 for values in lines.values())}
    for row in rows:
        tips=row.get('tooltips')
        if not tips:continue
        jar=row['source'].split('!/')[0];kept=[];notes=[]
        for tip in tips:
            target=(jar,tip[0],tip[3])
            if target in existing:notes.append('設定說明已有語系條目，交由語系檔翻譯，避免互相覆蓋')
            elif target in conflicts:notes.append('不同設定共用同一語系鍵，但原文不同，無法安全共用譯文')
            else:kept.append(tip)
        if kept:row['tooltips']=kept
        else:row.pop('tooltips',None)
        if notes:row['tooltip_note']='；'.join(sorted(set(notes)))
        # The config screen shows the language entry (its own row) instead of this comment.
        if not kept and any((jar,tip[0],tip[3]) in existing for tip in tips):row['tooltip_in_language']=True


# A string of three words or more (an apostrophe inside a word: "Where opponent's Pokemon spawns").
SENTENCE_LIKE=re.compile(r"\b[A-Za-z][A-Za-z']{2,} [A-Za-z][A-Za-z']{2,} [A-Za-z][A-Za-z']{2,}")
# Three English words or more in a row, short ones included ("Welcome to my shop"): words a player reads.
ENGLISH_WORDS=re.compile(r"\b[A-Za-z][A-Za-z']+(?:[ ,]+[A-Za-z][A-Za-z']*){2,}")
# Resource files of a mod checked for text no reader covers (Audit.unsupported_assets), and the kinds that hold game
# data only: models, sounds, shaders, fonts, animations, Minecraft's own texts (splashes: English in every language).
ASSET_FILE=re.compile(r'^assets/([a-z0-9_.\-]+)/([a-z0-9_.\-]+)/.+\.(?:json|txt|md)$')
ASSET_MACHINE={'lang','models','blockstates','textures','sounds','shaders','particles','animations','animation','geo',
               'font','atlases','post_effect','equipment','items','texts','optifine','emissive','skins','gltf','obj',
               'patchouli_books','books','book','guidebook','codex','lods','waypoints','dimension_effects','tips',
               # developer notes in animation files, Xaero's example entity icons, FancyMenu's music list, a web tool
               'attack_animations','spell_animations','player_animations','player_animation','entity','metadata','web',
               'configs','config','moonlight','load_screens','tlm_custom_pack'}
# Another language's copy: zh_cn/, _zh_cn/ (AE2 guides), zh_cn_0/, tr-TR.json; en_us is the text to check.
OTHER_LOCALE_PART=re.compile(r'(?:^|/)_?(?!en[_-]us(?:_\d)?(?:/|\.))[a-z]{2}[_-][a-z]{2}(?:_\d)?(?:/|\.(?:json|txt|md)$)',re.I)
ASSET_SENTENCE=re.compile(r"\b[A-Za-z][a-z']+(?:[ ,]+[A-Za-z][A-Za-z']*){3,}")
# Minecraft fills in only %s and %n$s; any other letter (%d, %2$i) makes the game show the whole text as written
# (TranslatableContents.decomposeTemplate fails and the key itself is shown).
UNRENDERED=re.compile(r'%(\d+\$)?([A-Za-rt-z])')
# A JSON text component naming a language key, with or without the text shown when no language file has it:
# {"translate": "incendium.item.necrotic_shield.desc1", "fallback": "Reacts to attacks with"} in a loot table's lore,
# {"translate": "Bastion Remnant Map"} as an item name. Either order of the two fields.
TRANSLATE_REF=re.compile(r'"translate"\s*:\s*"((?:\\.|[^"\\])*)"(?:\s*,\s*"fallback"\s*:\s*"((?:\\.|[^"\\])*)")?'
                         r'|"fallback"\s*:\s*"((?:\\.|[^"\\])*)"\s*,\s*"translate"\s*:\s*"((?:\\.|[^"\\])*)"')
DATA_KEY_FILE=re.compile(r'^data/([a-z0-9_.\-]+)/(?!lang/).+\.(?:json|mcfunction)$')


def data_key_refs(text):
    """(key, fallback or None) of every language key a data file's text components name (TRANSLATE_REF)."""
    def unquote(s):
        try:return json.loads('"'+s+'"') if s is not None else None
        except ValueError:return s
    for m in TRANSLATE_REF.finditer(text):
        key,fallback=(m[1],m[2]) if m[1] is not None else (m[4],m[3])
        yield unquote(key),unquote(fallback)


def has_path(data, path):
    """Whether parsed JSON has anything at `path`."""
    for part in path:
        try:data=data[part]
        except (KeyError,IndexError,TypeError):return False
    return True

def sentence_key(key):
    """Whether a language key is itself the English the game shows when no file has it ("I LOVE URANIUM")."""
    return bool(' ' in key.strip() and re.search(r'[A-Za-z]{2}',key) and not re.fullmatch(r'[a-z0-9_.:\-/ ]+\.[a-z0-9_]+',key))
NAME_KINDS=('block','item','entity','effect','fluid')

def mod_ids(z,names):
    """The mod ids a mod file declares: Forge/NeoForge [[mods]] or Fabric's fabric.mod.json id."""
    ids=declared_mods(z,names)
    if not ids and 'fabric.mod.json' in names:
        # Some fabric.mod.json files hold raw line breaks inside strings (Cobblemon Additions), which Fabric accepts.
        try:
            i=json.loads(z.read('fabric.mod.json').decode('utf-8-sig'),strict=False).get('id')
            if isinstance(i,str) and NAMESPACE.match(i):ids=[i]
        except (ValueError,UnicodeError,AttributeError):pass
    return ids

def renderable(text):
    """`text` with the parameters Minecraft cannot fill in (%2$i) written as ones it can (%2$s), and the changed ones."""
    changed=[m[0] for m in UNRENDERED.finditer(text)]
    return UNRENDERED.sub(lambda m:'%'+(m[1] or '')+'s',text),changed


class Audit:
    def __init__(self,out,decisions):
        self.out=out;out.mkdir(parents=True,exist_ok=True)
        self.rows=[];self.files=[];self.errors=[];self.repairs=[];self.counts=Counter();self.decisions=decisions
        self.mixin_targets=set()  # classes some Mixin changes when the game starts (see mixin_targets)
        self.registry=[]  # [file, mod, language key] of every biome, structure, structure set and dimension (REGISTRY_NAME)
        self.extra_keys=[]  # [source, key, English, zh_cn, row fields]: keys a mod's program asks for (unnamed_keys)
    def registry_names(self,label,names):
        for n in sorted(names):
            m=REGISTRY_NAME.search(n)
            if m and '/tags/' not in n:
                kind='biome' if m[2]=='biome' else 'dimension' if m[3] else 'structure'
                self.registry.append([label,m[1],f"{kind}.{m[1]}.{m[4].replace('/','.')}"])
    def missing_names(self,installed=None):
        """A language row for each name key no language file of the modpack has, its English made from the id the way
        the compass mods show it (ghostly_graveyard → Ghostly Graveyard). The row belongs to a mod file of that mod,
        so its translation goes into the translation resource pack like the mod's own text."""
        # The translation resource pack this program made holds keys added here earlier: they are not the mod's own.
        # Paxi's packs are read as references only (desktop_jobs.PAXI_PACKS): a name only they have still needs its row.
        have={r['key'] for r in self.rows if r['kind']=='language'
              and not r['source'].startswith(('resourcepacks/MCTranslator-zh_tw.zip!/','config/paxi/resourcepacks/'))}
        jars={}
        for label,mod,_ in self.registry:
            if label.startswith('mods/') and '!/' not in label:jars.setdefault(mod,label)
        for r in self.rows:
            m=re.match(r'(mods/[^!]+)!/assets/([a-z0-9_.\-]+)/lang/',r['source'])
            if m and r['kind']=='language':jars.setdefault(m[2],m[1])
        # Minecraft itself has no structure names in its language files (the compass mods carry some of them, Explorer's
        # Compass under structure.minecraft.*). Names under minecraft: (the game's own structures and groups, and those
        # mods add there: Trek's pillager_outpost_dark_forest) go into the language file of the mod that shows them.
        host=next((r['source'] for r in self.rows if r['kind']=='language' and r['key'].startswith('structure.minecraft.')
                   and re.match(r'mods/[^!]+!/assets/[a-z0-9_.\-]+/lang/en_us\.json$',r['source'])),None)
        wanted=list(self.registry)+([['minecraft','minecraft',f'structure.minecraft.{n}'] for n in VANILLA_STRUCTURES] if host else [])
        done=set()
        for _,mod,key in wanted:
            if key in have or key in done:continue
            if mod=='minecraft':
                if not host or not key.startswith('structure.'):continue
                source=host
            else:
                if mod not in jars or (installed is not None and mod not in installed):continue
                source=f'{jars[mod]}!/assets/{mod}/lang/en_us.json'
            done.add(key)
            words=[w for w in re.split(r'[_.\-]+',key.split('.',2)[2]) if w]
            self.add(source,key,' '.join(w[:1].upper()+w[1:] for w in words),None,kind='language')
            self.rows[-1]['name_from_id']=True;self.counts['names_from_ids']+=1
    def unnamed_keys(self,label,z,names,keys,constants):
        """Language keys a mod's program asks for that its language files miss, so the game shows them raw even in English.

        - The English sentence handed to Component.translatable as the key (Cobblemon Additions 4.1.6:
          "Spawner: %1$s\nOffset: %2$i"): an entry keyed by that sentence shows the translation. Parameters Minecraft
          cannot fill in become ones it can (renderable; the owner chose this on 2026-10-03) and are noted for checking.
        - Names written under another namespace than the one the mod registers its things with (the same mod registers
          cobblemon-additions:pokemon_spawner and names it block.bca.pokemon_spawner): an entry under the registered
          namespace with the English of the written one, only when the path is a string of the mod's program.
        missing_keys adds the rows, only for keys no language file of the modpack has."""
        ids=mod_ids(z,names)
        spaces=sorted({m[1] for n in names if (m:=re.match(r'assets/([a-z0-9_.\-]+)/lang/en_us\.json$',n))})
        home=ids[0] if len(ids)==1 else spaces[0] if len(spaces)==1 else None
        if not home:return
        for text in sorted(keys):
            if HAN.search(text) or len(text)>1200 or not (' ' in text.strip() and re.search(r'[A-Za-z]{3}',text)):continue
            en,changed=renderable(text);extra=dict(key_sentence=True)
            if changed:extra['format_fixed']=changed
            self.extra_keys.append([f'{label}!/assets/{home}/lang/en_us.json',text,en,None,extra])
        if len(ids)!=1 or ids[0] in spaces:return
        for space in spaces:
            try:
                en=parse(z.read(f'assets/{space}/lang/en_us.json'))
                cn=parse(z.read(f'assets/{space}/lang/zh_cn.json')) if f'assets/{space}/lang/zh_cn.json' in names else {}
            except (ValueError,UnicodeError,KeyError):continue
            for k,v in en.items():
                m=re.fullmatch(r'([a-z]+)\.'+re.escape(space)+r'\.([a-z0-9_/.\-]+)',k)
                if m and m[1] in NAME_KINDS and m[2] in constants and isinstance(v,str):
                    self.extra_keys.append([f'{label}!/assets/{ids[0]}/lang/en_us.json',f'{m[1]}.{ids[0]}.{m[2]}',v,
                                            cn.get(k) if isinstance(cn.get(k),str) else None,dict(key_from_namespace=[space,k])])
    def missing_keys(self):
        """Rows for the keys unnamed_keys found that no language file of the modpack has."""
        have={r['key'] for r in self.rows if r['kind']=='language'
              and not r['source'].startswith(('resourcepacks/MCTranslator-zh_tw.zip!/','config/paxi/resourcepacks/'))}
        # A key a data pack outside mods/ names (datapacks/, OpenLoader folders) is written through a mod file of
        # the same namespace, else through the first mod file with language files: the resource pack holds language
        # files of any namespace, and only mod files are recorded as what it translates.
        jars={}
        for r in self.rows:
            m=re.match(r'(mods/[^!]+)!/assets/([a-z0-9_.\-]+)/lang/',r['source'])
            if m and r['kind']=='language':jars.setdefault(m[2],m[1])
        first=min(jars.values()) if jars else None
        for source,key,en,cn,extra in self.extra_keys:
            if key in have:continue
            if extra.get('key_from_data') and not re.match(r'mods/[^!]+!/assets/',source):
                ns=re.search(r'assets/([a-z0-9_.\-]+)/lang/en_us\.json$',source)[1]
                host=jars.get(ns,first)
                if not host:
                    self.counts['data_keys_without_mod']+=1;continue
                source=f'{host}!/assets/{ns}/lang/en_us.json'
            have.add(key)
            self.add(source,key,en,None,cn,kind='language')
            self.rows[-1].update(extra);self.counts['keys_from_data' if extra.get('key_from_data') else 'keys_from_program']+=1
    def add(self,source,key,en,current,cn=None,kind='language'):
        if not any(isinstance(v,str) and v.strip() for v in (en,current,cn)):return
        row=dict(source=source,key=str(key),en=en,current=current,zh_cn=cn,kind=kind)
        flags=[]
        if current is None:flags.append('missing')
        else:
            if HAN.search(current) and CC.convert(current)!=current:flags.append('traditional_review')
            if LATIN.search(current):flags.append('mixed_english' if HAN.search(current) else 'english')
            if isinstance(en,str) and placeholders(en)!=placeholders(current):flags.append('parameter_mismatch')
            if re.search(r'__MC_(?:FMT|PH|NL|BOOK|BRACE)_\d+__|\ufffd',current):flags.append('broken_format')
        if kind in ('class_candidate','script_candidate'):flags.append('context_required')
        row['flags']=flags;row['fingerprint']=fingerprint(row)
        decision=self.decisions.get(row['fingerprint'])
        if decision and decision.get('status') in ('reviewed','keep_original') and decision.get('reason'):
            row['status']=decision['status'];row['reason']=decision['reason']
        elif not flags and current is not None and not re.search('[A-Za-z\u3400-\u9fff]',current):row['status']='nonlinguistic'
        else:row['status']='needs_review'
        self.counts[row['status']]+=1
        for flag in flags:self.counts[flag]+=1
        self.rows.append(row)
    def collection(self,label,names,read):
        first=len(self.rows);font=own_font_without_chinese(names,read)
        groups={}
        for n in names:
            m=LANG.match('/'+n)
            if m:
                folder,lang,ext=lang_parts(m);groups.setdefault((folder,ext.lower()),{})[lang.lower()]=n
        for (_,ext),langs in groups.items():
            try:
                def load(lang):
                    if lang not in langs:return {}
                    b=read(langs[lang])
                    if not b.strip():
                        self.counts['empty_language_files']+=1
                        return {}
                    if ext=='snbt':return quest_lang.parse(decode(b))
                    return parse(b) if ext=='json' else lang_table(decode(b),langs[lang])
                en=load('en_us')
                try:cn=load('zh_cn')
                except (ValueError,UnicodeError):
                    # A mod's optional Simplified Chinese can be malformed while its English is sound
                    # (Patchouli 1.20.1-84). Keep scanning from English and other sources instead of
                    # presenting the whole mod as damaged.
                    cn={};self.counts['broken_zh_cn_skipped']+=1
                if ext=='snbt':
                    # Description lines are rows of their own; Chinese lines count only where they line up.
                    self.counts['quest_language_files']+=1
                    en_table=en;en=quest_lang.flatten(en_table);cn=quest_lang.aligned(en_table,cn)
                try:
                    tw=load('zh_tw')
                    if ext=='snbt':tw=quest_lang.flatten(tw)
                except ValueError as e:
                    # The game cannot read a malformed zh_tw either; rebuild it from en_us/zh_cn.
                    if not (en or cn):raise
                    tw={};self.counts['broken_zh_tw_rebuilt']+=1
                    self.repairs.append([label,langs['zh_tw'],str(e)])
                source=label+'!/'+langs.get('en_us',langs.get('zh_tw',langs.get('zh_cn')))
                for k in sorted(set(en)|set(tw)|set(cn)):
                    self.add(source,k,en.get(k),tw.get(k),cn.get(k))
                # owo-lib's rich translations: a value may be a text component ({"text": …, "color": "gray"}). add()
                # keeps strings only, so these were dropped without a word (COBBLEVERSE owo 0.12); listed instead.
                rich=[(k,[v for _,f,v in leaves(en[k]) if f=='text' and LATIN.search(v)]) for k in sorted(en)
                      if isinstance(en[k],(dict,list)) and not isinstance(tw.get(k),(str,dict,list))]
                rich=[(k,words) for k,words in rich if words]
                # Each worded piece of a rich value is a row of its own, keyed [language key, path in the value]; the
                # zh_tw file gets the English component with only those words replaced, so colours stay (owo-lib reads
                # rich values in any language file, OwoTranslationMixin). A zh_tw that is rich already is the current text.
                for k,_ in rich:
                    for path,field,value in leaves(en[k]):
                        if field=='text' and LATIN.search(value):
                            mine=tw.get(k) if isinstance(tw.get(k),(dict,list)) else None
                            self.add(source,json.dumps([k,*path]),value,at(mine,path) if mine is not None else None,
                                     at(cn.get(k),path) if isinstance(cn.get(k),(dict,list)) else None)
                            self.rows[-1].update(rich=True,rich_en=en[k])
                    self.counts['rich_language_values']+=1
                # The translation resource pack's own zh_tw (no English beside it): its rich pieces are what the game
                # shows, read on a rerun as the current text of the rows above.
                for k,v in tw.items() if not en else ():
                    for path,field,value in leaves(v) if isinstance(v,(dict,list)) else ():
                        if field=='text' and value.strip():self.add(source,json.dumps([k,*path]),None,value)
            except Exception as e:self.errors.append([label,langs,str(e)])
        for row in self.rows[first:] if font else ():
            if row['kind']=='language':row['no_chinese_font']=label+'!/'+font
        for n in sorted(names):
            # Ice and Fire's bestiary pages: plain text the book reads through the resource manager from
            # lang/bestiary/<language>_0/, the game's language first, then en_us_0 (BestiaryScreen.writeFromTxt).
            # A zh_tw_0 page with no English beside it is the translation resource pack's own copy (read on a rerun).
            if not BESTIARY.search(n) and not (BESTIARY.search(n.replace('/zh_tw_0/','/en_us_0/')) and '/zh_tw_0/' in n
                                               and n.replace('/zh_tw_0/','/en_us_0/') not in names):continue
            try:
                raw=read(n);tw,cn=n.replace('/en_us_0/','/zh_tw_0/'),n.replace('/en_us_0/','/zh_cn_0/')
                if not decode(raw).strip():continue
                self.add(label+'!/'+n,'text',decode(raw),decode(read(tw)) if tw in names else None,decode(read(cn)) if cn in names else None,'book')
            except Exception as e:self.errors.append([label,n,str(e)])
        for n in sorted(names):
            # Text files a mod reads through the resource manager whatever the language (RESOURCE_TEXTS): the
            # translation resource pack's copy at the same path is the one the game reads. In that pack the file is the
            # Chinese the game shows (read on a rerun as the current text).
            if n not in RESOURCE_TEXTS:continue
            try:
                text=decode(read(n))
                if not text.strip():continue
                own=label.endswith('MCTranslator-zh_tw.zip')
                self.add(label+'!/'+n,'text',None if own else text,text if own else None,None,'book')
                self.rows[-1]['resource_text']=True
            except Exception as e:self.errors.append([label,n,str(e)])
        for n in names:
            if not BOOK.search('/'+n) or not n.endswith(('.json','.txt')):continue
            # Other languages are represented by the corresponding English/TW row.
            if re.search(r'/(?!en_us/|zh_tw/)[a-z]{2}_(?:[a-z]{2}|\d{3})/',n,re.I):continue
            # Another language's copy of an English page under a code of its own (Alex's Caves books/tok/: Toki Pona).
            parts=n.split('/')
            if any(p not in ('en_us','zh_tw','zh_cn') and '/'.join(parts[:i]+['en_us']+parts[i+1:]) in names for i,p in enumerate(parts[:-1])):continue
            if '/models/' in '/'+n or '/textures/' in '/'+n:continue  # a block model's "credit": Made with Blockbench
            if '/zh_tw/' in n and n.replace('/zh_tw/','/en_us/') in names:continue
            try:
                target=n.replace('/en_us/','/zh_tw/');c=n.replace('/en_us/','/zh_cn/')
                raw=read(n);twraw=read(target) if target in names else None;cnraw=read(c) if c!=n and c in names else None
                if not decode(raw).strip():
                    # Some mods ship 0-byte placeholder pages; there is no text to translate or show.
                    self.counts['empty_book_skipped']+=1;continue
                if n.endswith('.txt'):
                    self.add(label+'!/'+n,'text',decode(raw),decode(twraw) if twraw else None,decode(cnraw) if cnraw else None,'book');continue
                en=parse(raw);tw=parse(twraw) if twraw else {};cn=parse(cnraw) if cnraw else {}
                text=lambda data:{tuple(p) for p,f,v in leaves(data) if book_text_path(p) and not NOT_TEXT_FIELD.search(str(f))
                                  and (f in DISPLAY or HAN.search(v) or (LATIN.search(v) and ' ' in v))}
                shown=text(cn) if cn and not twraw else set()
                # Only paragraphs the English has no place for at all (pages 2-9 of a 1-page stand-in) make the Chinese
                # the shape: a field the English holds with something else, such as an id the Chinese copy wrote in
                # Chinese (Ice and Fire's Tinkers book: "modifier": "frost" / "霜冻"), keeps the English file's shape.
                missing={p for p in shown if not has_path(en,p)}
                if missing:
                    # The author wrote the page out in Simplified Chinese only and left a shorter English stand-in
                    # (Jerotes Village's Second Round World guide: 9 pages in zh_cn, 1 unrelated page in en_us). The
                    # Traditional copy follows the Chinese pages; the English does not match them, so it is not compared.
                    for path,field,value in leaves(cn):
                        if tuple(path) in shown:
                            self.add(label+'!/'+n,json.dumps(path),None,None,value,'book')
                            self.rows[-1].update(cn_shape=True,stand_in=sorted({v for _,_,v in leaves(en)}))
                    self.counts['books_longer_in_chinese']+=1;continue
                for path,field,value in leaves(en):
                    if not book_text_path(path):
                        # Kept solely to compare old outputs with the original, never a translation candidate.
                        # Own-pack rows also carry these values so the mod row sees what the game actually reads.
                        if value.strip():
                            self.add(label+'!/'+n,json.dumps(path),value,at(tw,path),None,'book')
                            self.rows[-1]['book_code']=True
                        continue
                    if NOT_TEXT_FIELD.search(str(field)):continue
                    if field in DISPLAY or HAN.search(value) or (LATIN.search(value) and ' ' in value):
                        self.add(label+'!/'+n,json.dumps(path),value,at(tw,path),at(cn,path),'book')
            except Exception as e:self.errors.append([label,n,str(e)])
        for n in sorted(names):
            # Words a data pack shows as written: structures (NPC names, shop categories, signs, books), functions
            # (tellraw, books it gives), loot tables and advancements, RCT trainer names; see embedded_text.
            if not embedded_text.is_file('/'+n):continue
            try:
                for key,text in embedded_text.units(n,read(n)):self.add(label+'!/'+n,key,None,text,kind='embedded_text')
                self.counts['embedded_text_files']+=1
            except Exception as e:self.errors.append([label,n,'embedded text: '+str(e)])
        for n in sorted(names):
            if not DATA_TEXT.search('/'+n):continue
            try:
                fields=data_text_fields(n)
                for path,field,value in leaves(parse(read(n))):
                    if field not in fields or not value.strip():continue
                    # Chinese is what the game shows (converted to Taiwan wording); English needs a translation.
                    if HAN.search(value):self.add(label+'!/'+n,json.dumps(path),None,value,kind='data_text')
                    elif LATIN.search(value):self.add(label+'!/'+n,json.dumps(path),value,None,kind='data_text')
                self.counts['data_text_files']+=1
            except Exception as e:self.errors.append([label,n,str(e)])
        self.data_keys(label,names,read)
        for n in sorted(names):
            # A mod's book written in several languages in one file ({"en_us": …, "ja_jp": …}), read in the game's
            # language (desktop_jobs.INLINE_ZH_TW): Chrono Dawn's Chronicle.
            if not INLINE_ASSETS.search(n):continue
            try:
                for path,texts in inline_languages(parse(read(n)),short=True):
                    shown=inline_field(n,texts)
                    self.add(label+'!/'+n,json.dumps(path),texts.get('en_us',texts.get('en')),texts.get(shown),
                             texts.get('zh_cn',texts.get('zh')),kind='inline_lang')
            except Exception as e:self.errors.append([label,n,str(e)])
    def data_keys(self,label,names,read):
        """Language keys a data file's text names (loot table names and lore, advancement titles, tellraw), kept for
        missing_keys: when no language file of the modpack has the key, the game shows the fallback or the key itself,
        in English whatever the language (Incendium 5.4.4 ships no language file at all; ATi Structures names loot
        "Uranium Tipped Arrow" by key). An entry under that key in the translation resource pack shows the
        translation. Keys with neither a fallback nor English of their own (rechiseled.advancement.….title) give the
        player nothing to translate and are left out."""
        for n in sorted(names):
            # The last data/ of the path is the pack's own (OpenLoader: config/openloader/data/<pack>/data/<mod>/...).
            m=([x for x in re.finditer(r'(?<![^/])data/([a-z0-9_.\-]+)/',n)] or [None])[-1]
            if not m or not re.search(r'\.(?:json|mcfunction)$',n) or n[m.end():].startswith('lang/') or '!/' in n:continue
            sentences=any(r.search('/'+n) for r,_ in DATA_KEY_SENTENCES)
            try:
                raw=read(n)
                if len(raw)>2*1024*1024 or (b'"translate"' not in raw and not sentences):continue
                text=decode(raw)
            except Exception:continue
            where=(label+'!/'+n) if label!='instance' else n
            source_of=lambda ns:f'{label}!/assets/{ns}/lang/en_us.json' if label!='instance' else f'instance!/assets/{ns}/lang/en_us.json'
            fields=next((f for r,f in DATA_KEY_SENTENCES if r.search('/'+n)),None)
            if fields:
                try:data=parse(raw)
                except ValueError:data=None
                for path,field,value in leaves(data) if data is not None else ():
                    # "/name": only the file's own top-level field (a miniboss's gear has names of its own)
                    if (field in fields or (len(path)==1 and '/'+field in fields)) and shown_as_key(value,bool(ORIGIN_POWERS.search('/'+n))):
                        self.extra_keys.append([source_of(m[1]),value,value,None,dict(key_from_data=where,
                            key_from_data_path=json.dumps(path),key_sentence=True)])
            for key,fallback in data_key_refs(text):
                if not isinstance(key,str) or not key.strip() or not re.search('[A-Za-z]',key) or '\n' in key:continue
                # A capitalised word used as the key is the name shown too (ATi Structures 1.4.6 loot: {"translate":
                # "RedBull"}, "Chlorophyll", "Indestructible "); a lower-case word could be a real key and is not.
                word=bool(re.fullmatch(r"\s*[A-Z][A-Za-z'\-]{2,}\s*",key))
                en=fallback if isinstance(fallback,str) and fallback.strip() else key if sentence_key(key) or word else None
                if en is None:continue
                self.extra_keys.append([source_of(m[1]),key,en,None,dict(key_from_data=where)])
    def unsupported_data(self,label,names,read):
        """A mod's data-pack JSON whose display fields hold a sentence (Chinese, or three English words or more), in a
        format no reader covers: listed once per folder (data/<mod>/<kind>/) so a whole kind of text (quests,
        dialogue, NPC names) is never silently left out. Fields other than display ones (a tag file's "__comment")
        are a developer's notes and are not listed."""
        found=defaultdict(list)
        for n in sorted(names):
            m=DATA_JSON.match(n)
            if (not m or DATA_TEXT.search('/'+n) or BOOK.search('/'+n) or embedded_text.is_file('/'+n)
                    or any(r.search('/'+n) for r,_ in DATA_KEY_SENTENCES)
                    or m[2] in ('lang','patchouli_books','tags','recipe','recipes','worldgen')
                    # Supplementaries 3.1.43: a flute song's "name" is only its key and recording file name
                    # (Song.getTranslationKey, used by SongsManager as a map key and in new File(...)), never shown.
                    or n.startswith('data/supplementaries/flute_songs/')
                    # Torches Becomes Sunlight 0.4.9: a dialogue's "title" and "description" are only saved and loaded
                    # (Dialogue.serializeNBT); its lines are language keys (dialogue.frostnova_fight.main1).
                    or n.startswith('data/torchesbecomesunlight/dialogue/')):continue
            try:
                raw=read(n)
                for _,field,value in leaves(parse(raw)):
                    if field in DISPLAY and ((HAN.search(value) and SENTENCE.search(value))
                                             or (not HAN.search(value) and ENGLISH_WORDS.search(value))):
                        found[f'data/{m[1]}/{m[2]}/'].append((n,value));break
            except Exception:continue
        for folder,files in found.items():
            n,value=files[0]
            self.add(label+'!/'+folder,'folder',None,f'{len(files)} 個資料檔含顯示文字，例如 {n}：{value[:200]}',kind='unsupported_config_text')
            self.counts['unsupported_data_text_files']+=len(files)
    def unsupported_assets(self,label,names,read,first):
        """A mod's resource files (assets/<mod>/<kind>/) holding sentences that no reader turned into rows (rows from
        `first` on are this file's): listed once per folder, so a mod's own book, wiki or info page in a format of its
        own is never silently counted as done (the 2026-10-03 inventory found Ice and Fire's bestiary, Chrono Dawn's
        Chronicle and a Simplified wiki this way). Kinds that are game data only (models, sounds, fonts...) and other
        languages' copies are not read."""
        produced={r['source'].split('!/',1)[-1] for r in self.rows[first:]}
        found=defaultdict(list)
        for n in sorted(names):
            m=ASSET_FILE.match(n)
            if not m or m[2] in ASSET_MACHINE or n in produced or OTHER_LOCALE_PART.search(n) or NOT_TEXT_FILE.search(n):continue
            try:
                raw=read(n)
                if len(raw)>4*1024*1024:continue
                text=decode(raw)
                data=parse(raw) if n.endswith('.json') else None
                values=[v for _,f,v in leaves(data) if not str(f).startswith('_') and not NOT_TEXT_FIELD.search(str(f))] \
                       if n.endswith('.json') else text.splitlines()
                # Short labels count too where the field says so (Better Pokédex Scanner: "headerLabel": "Regional
                # Variation", "aspectLabels": {...}): two words are not a sentence, but they are shown.
                labels=[v for path,f,v in leaves(data) if LATIN.search(v) and (str(f).endswith('Label') or
                        (len(path)>1 and str(path[-2]).endswith('Labels')))] if data is not None else []
            except Exception:continue
            hit=next((v for v in values if (len(HAN.findall(v))>=2 and not other_language(n)) or ASSET_SENTENCE.search(v)),None) \
                or next(iter(labels),None)
            if hit:found[f'assets/{m[1]}/{m[2]}/'].append((n,hit))
        for folder,files in found.items():
            n,value=files[0]
            self.add(label+'!/'+folder,'folder',None,f'{len(files)} 個資源檔含有文字，例如 {n}：{value.strip()[:200]}',kind='unsupported_config_text')
            self.counts['unsupported_asset_text_files']+=len(files)
    def archive(self,p,label):
        self.counts['archives']+=1
        first_row=len(self.rows)
        try:
            with zipfile.ZipFile(p) as z:
                names=set(z.namelist())
                for info in z.infolist():
                    self.files.append(dict(source=label+'!/'+info.filename,size=info.file_size,crc=info.CRC,kind='class' if info.filename.endswith('.class') else 'resource'))
                self.collection(label,names,z.read)
                self.unsupported_data(label,names,z.read)
                self.unsupported_assets(label,names,z.read,first_row)
                self.registry_names(label,names)
                self.nested(z,label,names)
                screen=False;linked=[];literals=[];compared=set();keys=set();constants_seen=set()
                flow=JarFlow.of_zip(z)  # follows a text a class hands to a helper method or field of this file
                ships_lang=any(re.match(r'assets/[^/]+/lang/[^/]+\.json$',x) for x in names)
                for n in names:
                    if not n.endswith('.class'):continue
                    try:
                        raw=z.read(n)
                        screen|=CONFIG_SCREEN in raw
                        # A data generator (Forge/NeoForge/Fabric LanguageProvider) writes the mod's language files
                        # while the mod is built; the game reads those files, never these strings.
                        generator=ships_lang and b'LanguageProvider' in raw
                        if MIXIN in raw:self.mixin_targets|=mixin_targets(raw)
                        try:
                            cf,safe=proven_strings(raw,flow);constants=cf.utf.items();keys|=cf.keys;constants_seen|=set(cf.utf.values())
                            tips=config_tooltips(raw) if any('設定說明' in use for _,use in safe.values()) else {}
                            developer=developer_strings(raw)
                            _,plain,seen=plain_strings(raw);compared|=seen
                        except (ValueError,KeyError,IndexError,struct.error,UnicodeError):
                            # An unsupported class remains visible for inspection; it is never writable.
                            safe={};tips={};developer=set();plain={};constants=enumerate(utf8_constants(raw))
                        for i,s in constants:
                            if (i in safe and LATIN.search(s)) or HAN.search(s) or (len(s)<1200 and SENTENCE_LIKE.search(s)):
                                supported=i in safe and label.startswith('mods/') and label.count('!/')==0
                                self.add(label+'!/'+n,i,None,s,kind='class_display' if supported else 'class_candidate')
                                if not supported and i in developer:self.rows[-1]['developer_use']=True
                                if not supported and generator:self.rows[-1]['language_generator']=True
                                if not supported and i in plain and HAN.search(s):literals.append(self.rows[-1])
                                if supported:
                                    self.rows[-1]['display_use']=safe[i][1]
                                    if tips.get(i):linked.append((self.rows[-1],tips[i]))
                    except Exception as e:self.errors.append([label,n,'class extraction: '+str(e)])
                if label.startswith('mods/') and label.count('!/')==0:self.unnamed_keys(label,z,names,keys,constants_seen)
                # Chinese literals a class of this file compares with keep their characters in every class.
                for row in literals:
                    if row['current'] not in compared:row['plain_literal']=True
                if linked and label.startswith('mods/') and label.count('!/')==0:
                    mods=declared_mods(z,names)
                    for row,tips in linked:
                        found=set()
                        for kind,text,part,parts in tips:
                            # NeoForge's own screen names a value <modid>.configuration.<name> when the mod gave no
                            # key: only for a mod (one per file) that opens that screen. Configured needs the mod's key.
                            if kind=='name' and not (screen and len(mods)==1):continue
                            key=text if kind=='key' else f'{mods[0]}.configuration.{text}'
                            if mods and LANG_KEY.match(key):found.add((key+'.tooltip',part,parts,f'assets/{mods[0]}/lang/zh_tw.json'))
                        if found:row['tooltips']=[list(t) for t in sorted(found)]
                    exclude_tooltip_conflicts(self.rows[first_row:])
        except Exception as e:self.errors.append([label,str(e)])
    def nested(self,z,label,names):
        # Jar-in-jar libraries (META-INF/jarjar etc.) ship their own language files; sources get a
        # second '!/' so writers can tell they live inside an embedded jar.
        for n in sorted(names):
            if not n.lower().endswith('.jar'):continue
            try:
                if z.getinfo(n).file_size>512*1024*1024:raise ValueError('embedded jar is larger than 512 MB')
                with zipfile.ZipFile(io.BytesIO(z.read(n))) as inner:
                    self.counts['nested_archives']+=1
                    self.collection(label+'!/'+n,set(inner.namelist()),inner.read)
            except Exception as e:self.errors.append([label,n,'nested jar: '+str(e)])
    def loose(self,root):
        paths=[]
        for folder in LOOSE_FOLDERS+CONTENT_PACK_FOLDERS:
            paths.extend(p for p in (root/folder).rglob('*') if p.is_file() and p.suffix not in ('.zip','.jar'))
        paths.extend(p for p in (root/'saves').rglob('*') if p.is_file() and 'ftbquests' in str(p).lower())
        # A shader pack kept as a folder: only its option names (shaders/lang/en_US.lang), which Iris and Oculus look up
        # in the game's language first (MixinClientLanguage: zh_tw, then en_us; file names are read lower-cased).
        paths.extend(p for p in (root/'shaderpacks').rglob('*.lang') if p.is_file() and SHADER_LANG.search(p.relative_to(root).as_posix()))
        # A copy of the quests some modpacks keep beside them (The Foll): FTB Quests never reads it.
        unread=[p for p in paths if p.relative_to(root).as_posix().startswith(NOT_READ)]
        self.counts['not_read_by_game']+=len(unread)
        if unread:paths=[p for p in paths if p not in set(unread)]
        names={p.relative_to(root).as_posix():p for p in paths}
        self.collection('instance',set(names),lambda n:names[n].read_bytes())
        self.registry_names('instance',names)  # data packs in folders (OpenLoader, datapacks)
        for n,p in names.items():
            self.files.append(dict(source=n,size=p.stat().st_size,kind='loose'))
            if p.suffix=='.class':
                try:
                    for i,s in enumerate(utf8_constants(p.read_bytes())):
                        if HAN.search(s) or (len(s)<1200 and SENTENCE_LIKE.search(s)):
                            self.add(n,i,None,s,kind='class_candidate')
                except Exception as e:self.errors.append([n,'loose class extraction: '+str(e)])
                continue
            if p.suffix.lower() in ('.data','.cache'):
                try:
                    for path,field,value in leaves(parse_binary_nbt(p.read_bytes())):
                        if field in DISPLAY or HAN.search(value):self.add(n,json.dumps(path),None,value,kind='binary_config_candidate')
                    self.counts['binary_config_files']+=1
                except Exception as e:self.errors.append([n,'binary configuration: '+str(e)])
                continue
            if LANG.match('/'+n) or BOOK.search('/'+n) or DATA_TEXT.search('/'+n):continue
            if n.split('/',1)[0] in CONTENT_PACK_FOLDERS:
                # Beside language files, a content pack shows Chinese of its own only in display fields
                # (TACZ text_show "text": a brand name printed on the gun model).
                if p.suffix.lower()=='.json':
                    try:
                        for path,field,value in leaves(parse(p.read_bytes())):
                            if field in DISPLAY and HAN.search(value):self.add(n,json.dumps(path),None,value,kind='config')
                    except (ValueError,UnicodeError):pass
                continue
            if p.suffix not in ('.js','.zs','.json','.snbt','.toml','.txt','.local','.lang','.cfg','.yaml','.yml','.properties'):continue
            if NOT_TEXT_FILE.search(n):continue  # notes for people (readme, notice), tool caches, IDE files
            # A FancyMenu layout is read as words shown as written (embedded_text.fancymenu_units, in collection above):
            # its English labels too, and the same row stays the same on a rerun once it is Chinese.
            if FANCYMENU.search(n):continue
            try:
                raw=decode(p.read_bytes())
                if p.suffix=='.snbt':
                    # FTB Quests 1.20.1 and other SNBT files hold their text inline: every Chinese string that is
                    # not a key (titles, subtitles, descriptions) is a row of its own, keyed by line.
                    lines=raw.splitlines()
                    # A quest chapter's titles, subtitles, descriptions and hover lines are read as words shown as
                    # written (embedded_text.ftb_units, in collection above); the rest of the file stays here.
                    quests=embedded_text.FTB_QUESTS.search(n)
                    claimed={start for start,_,_,_,field in embedded_text.snbt_values(raw) if field in embedded_text.FTB_FIELDS} if quests else set()
                    for lineno,i,value,is_key,start,_ in string_literals(raw,'.snbt'):
                        if is_key or start in claimed:continue
                        # English is listed where the line names it as display text (title: "..."); array lines are below.
                        line=lines[lineno-1]
                        if HAN.search(value) or (LATIN.search(value) and re.search(r'\b(title|subtitle|text|Name)\b',line)
                                                 and not re.search(r'\b(?:description|Lore):\s*\[',line)):
                            self.add(n,f'{lineno}:{i}',None,value,kind='snbt_display_array')
                    for m in re.finditer(r'\b(?:Lore):\s*\[(?:"(?:\\.|[^"\\])*"|[^"\]])*\]' if quests else
                                         r'\b(?:description|Lore):\s*\[(?:"(?:\\.|[^"\\])*"|[^"\]])*\]',raw):
                        for i,s in enumerate(re.finditer(r'"(?:\\.|[^"\\])*"',m[0])):
                            value=json.loads(s[0])
                            if not HAN.search(value):self.add(n,f'array@{m.start()}:{i}',None,value,kind='snbt_display_array')
                if p.suffix=='.json':
                    if not raw.strip():
                        self.counts['empty_config_files']+=1;continue
                    data=parse(p.read_bytes());inline=set()
                    if VAULTPATCHER_MODULE.match(n):
                        self.vaultpatcher_module(n,data);continue
                    for path,texts in inline_languages(data):
                        # {"en_us": "...", "zh_cn": "..."}: one text in several languages (Ponderer scenes)
                        inline.add(tuple(path))
                        self.add(n,json.dumps(path),texts.get('en_us'),texts.get('zh_tw'),texts.get('zh_cn'),kind='inline_lang')
                    for path,field,value in leaves(data):
                        if tuple(path[:-1]) in inline:continue
                        if field in DISPLAY or HAN.search(value):self.add(n,json.dumps(path),None,value,kind='config')
                elif p.suffix!='.snbt':  # SNBT text is read above
                    lines=raw.splitlines()
                    for lineno,i,value,is_key,_,_ in string_literals(raw,p.suffix,n):
                        if is_key:continue  # a setting's or an object's name, not text
                        if (p.suffix in ('.cfg','.yaml','.yml','.properties') or FANCYMENU.search(n)) and not HAN.search(value):continue  # English stays unlisted
                        line=lines[lineno-1]
                        visible=HAN.search(value) or re.search(r'\b(title|subtitle|description|Text\.of|text\.add|tooltip|displayName|label|message)\b'
                                                               r'|\.(?:add(?:Shift)?Tooltip|setDisplayName|addJEIInfo|addInfo)\(',line)
                        if visible and (HAN.search(value) or LATIN.search(value)):
                            self.add(n,f'{lineno}:{i}',None,value,kind='script_candidate' if p.suffix in SCRIPT_SUFFIXES else 'config')
                            # A plain note read by some mod (welcome.txt): converted, but no reader was checked.
                            if p.suffix=='.txt' and not FANCYMENU.search(n) and plain_text(raw):self.rows[-1]['unverified']=True
            except Exception as e:
                if p.suffix.lower()=='.json' and isinstance(e,(ValueError,UnicodeError)):
                    # OpenLoader also stores recipes, affixes and combat numbers under config. Broken JSON
                    # with no display-looking text is a game-data problem, not a translation failure.
                    try:text=decode(p.read_bytes())
                    except (OSError,UnicodeError):text=''
                    display=re.search(r'(?i)["\x27](?:title|name|description|label|tooltip|message|text|lore)["\x27]\s*:',text)
                    if not HAN.search(text) and not display:
                        self.counts['invalid_nontext_json_skipped']+=1;continue
                self.errors.append([n,str(e)])
        # Do not silently lose a future shop/config format. In a file that produced no row above, Chinese in quotes
        # is converted to Taiwan wording in place, marked as not proven to be read (unverified_literals); what is
        # left (Chinese outside quotes, a likely display field in English) is listed as an unsupported candidate.
        produced={r['source'].removeprefix('instance!/') for r in self.rows}
        for n,p in names.items():
            content=n.split('/',1)[0] in CONTENT_PACK_FOLDERS
            # Another language's file (Konkrete's locals/de_de.local) and a world's own data (an FTB Quests team name in
            # saves/) are not text to translate (Elemental Awakening 2026-10-05).
            if (n in produced or LANG.match('/'+n) or BOOK.search('/'+n) or DATA_TEXT.search('/'+n) or (content and p.suffix.lower()!='.json')
                    or p.suffix.lower() not in TEXT_CONFIG_SUFFIXES or p.stat().st_size>16*1024*1024
                    or n.startswith('saves/') or foreign_file(n)):continue
            try:
                text=decode(p.read_bytes())
                if '\0' in text:continue
            except (OSError,UnicodeError):continue
            # A content pack's own data (TACZ gun definitions, model files) is read for display fields only.
            sample=unsupported_sample(n,self.unverified_literals(n,text,content),root,strict=content)
            if sample:
                self.add(n,'file',None,sample[:500],kind='unsupported_config_text')
                self.counts['unsupported_config_text_files']+=1
        self.unscanned(root)
    def unscanned(self,root):
        """List text in folders no reader covers, so a new kind of text (CraftTweaker scripts, TACZ gun packs) is
        never silently left out: a text file with Chinese, a language file, or an archive carrying language files,
        in any top-level folder of the modpack other than those scanned and those holding no player text.
        Language files there are read like any other (a missing zh_tw.json is added beside them) and Chinese in
        quotes is converted in place (unverified_literals); both are marked unverified, since no mod's code was
        checked to read them. What is left is listed in the report as a format not supported yet."""
        scanned={f.casefold() for f in LOOSE_FOLDERS+CONTENT_PACK_FOLDERS+('mods',)};langs=[]
        try:folders=[d for d in root.iterdir() if d.is_dir() and d.name.casefold() not in scanned|NOT_PLAYER_TEXT]
        except OSError:return
        for folder in sorted(folders):
            for p in sorted(folder.rglob('*')):
                if not p.is_file():continue
                n=p.relative_to(root).as_posix();suffix=p.suffix.lower()
                try:
                    if suffix in ('.zip','.jar'):
                        if p.stat().st_size>512*1024*1024:continue
                        with zipfile.ZipFile(p) as z:found=sorted(x for x in z.namelist() if LANG.match('/'+x))
                        if found:
                            self.add(n,'file',None,'含有語系檔：'+'、'.join(found[:3]),kind='unsupported_config_text')
                            self.counts['unscanned_text_files']+=1
                        continue
                    if suffix not in TEXT_CONFIG_SUFFIXES or p.stat().st_size>16*1024*1024:continue
                    text=decode(p.read_bytes())
                except (OSError,UnicodeError,ValueError,zipfile.BadZipFile):continue
                if '\0' in text:continue
                if LANG.match('/'+n):langs.append(n);continue  # read below as language files
                sample=unsupported_sample(n,self.unverified_literals(n,text,True),root,strict=True)
                if sample:
                    self.add(n,'file',None,sample[:500],kind='unsupported_config_text')
                    self.counts['unscanned_text_files']+=1
        if langs:
            first=len(self.rows);files={n:root/n for n in langs}
            self.collection('instance',set(files),lambda n:files[n].read_bytes())
            for row in self.rows[first:]:row['unverified']=True
            self.counts['unverified_language_rows']+=len(self.rows)-first
    def vaultpatcher_module(self,n,data):
        """VaultPatcher (me.fengming.vaultpatcher_asm, 1.5.2) swaps each pair's "key" string in the named classes for
        its "value" as the game loads them (LdcNodeHandler), so the value is what the player reads. Only values are rows:
        a key is the class's own English the swap looks for, and a value also used as a key elsewhere in the file is
        left alone, as converting it would change what that pair looks for."""
        entries=[e for e in data if isinstance(e,dict)] if isinstance(data,list) else []
        keys={p.get('key') for e in entries for p in (e.get('pairs') or []) if isinstance(p,dict)}
        for i,e in enumerate(data if isinstance(data,list) else []):
            if not isinstance(e,dict) or not isinstance(e.get('pairs'),list):continue
            for j,pair in enumerate(e['pairs']):
                if not isinstance(pair,dict):continue
                value=pair.get('value')
                if isinstance(value,str) and HAN.search(value) and value not in keys:
                    self.add(n,json.dumps([i,'pairs',j,'value']),None,value,kind='config')
        self.counts['vaultpatcher_modules']+=1
    def unverified_literals(self,n,text,strict):
        """Rows for the Chinese strings of a file no reader covers, to be converted to Taiwan wording in place;
        returns the text with every quoted string blanked, so what is left over can still be listed.

        Only quoted strings that are not keys count (string_literals, the same reader the writer and the read-back
        use); strict keeps JSON to display fields, as a model's bone names or a gun's identifier are names other
        files look up. Saves (player progress), other languages' files and tool caches are never touched."""
        suffix=PurePosixPath(n).suffix.lower()
        if (suffix not in UNVERIFIED_SUFFIXES or n.startswith('saves/') or NOT_TEXT_FILE.search(n)
                or re.search(r'(?:^|/)lang/',n) or other_language(n)):return text
        try:literals=list(string_literals(text,suffix,n))
        except Exception:return text
        starts=[0]
        for line in text.splitlines(True):starts.append(starts[-1]+len(line))
        blank=list(text);fields=defaultdict(set)
        if strict and suffix=='.json':
            # Each value's field, arrays included (an "author": [...] list names its people on lines of their own).
            try:
                for _,field,value in leaves(parse(text.encode('utf-8'))):fields[value].add(field)
            except ValueError:pass
        for lineno,i,value,is_key,start,end in literals:
            if strict and suffix=='.json' and not is_key and HAN.search(value):
                line_field=re.search(r'"([^"]+)"\s*:\s*$',text[starts[lineno-1]:start])
                names=fields.get(value) or ({line_field[1]} if line_field else set())
                if not names or not names<=DISPLAY:
                    # A sentence under a field of unknown use stays in the text, so it is listed; a name is not.
                    if (not SENTENCE.search(value) or any(NOT_TEXT_FIELD.search(str(f)) for f in names)
                            or re.search(r"['\";]",value)):
                        blank[start:end]=' '*(end-start)  # a name, an author list or a model's expression
                    continue
            blank[start:end]=' '*(end-start)
            if is_key or not HAN.search(value):continue
            self.add(n,f'{lineno}:{i}',None,value,kind='config');self.rows[-1]['unverified']=True
            self.counts['unverified_literals']+=1
        return ''.join(blank)
    def finish(self,details='full',quiet=False):
        # details: 'full' writes plain lists (command-line audits); 'compressed' writes the two lists the
        # desktop report keeps for diagnosis as .gz; 'summary' writes the counts only.
        lists=[('files.jsonl',self.files),('strings.jsonl',self.rows),('pending.jsonl',[r for r in self.rows if r['status']=='needs_review'])]
        for name,items in lists if details=='full' else lists[:2] if details=='compressed' else []:
            with ((self.out/name).open('w',encoding='utf-8') if details=='full'
                  else gzip.open(self.out/(name+'.gz'),'wt',encoding='utf-8',compresslevel=5)) as f:
                for row in items:f.write(json.dumps(row,ensure_ascii=False)+'\n')
        summary=dict(counts=dict(self.counts),file_entries=len(self.files),text_records=len(self.rows),errors=self.errors,repairs=self.repairs,complete=self.counts['needs_review']==0 and not self.errors,limits=['靜態程式字串為待查候選，無法證明所有動態組句與遊戲畫面均已實測。','其他語言資源保留原文，檢查 zh_tw 的實際內容與缺漏。'])
        (self.out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
        if not quiet:
            print(json.dumps({k:v for k,v in summary.items() if k!='errors'},ensure_ascii=False));print('Errors:',len(self.errors))
        return 0 if summary['complete'] else 1

def main():
    ap=argparse.ArgumentParser();ap.add_argument('root',type=Path);ap.add_argument('--output',type=Path,required=True);ap.add_argument('--decisions',type=Path);args=ap.parse_args()
    decisions=json.loads(args.decisions.read_text(encoding='utf-8')) if args.decisions else {}
    audit=Audit(args.output,decisions)
    for folder in ('mods','resourcepacks','datapacks','config/openloader','config/paxi/datapacks'):
        for p in sorted((args.root/folder).rglob('*')):
            if p.suffix in ('.jar','.zip'):audit.archive(p,p.relative_to(args.root).as_posix())
    audit.loose(args.root)
    return audit.finish()
if __name__=='__main__':raise SystemExit(main())
