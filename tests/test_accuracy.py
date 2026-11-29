"""What makes later translations more accurate: AI checking doubts, reusing earlier AI work,
and confirming many rows at once."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import collections
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
import unittest.mock
from unittest.mock import patch

from mc_zh_tw_translator import codex_bridge as ai, desktop_jobs as jobs
from mc_zh_tw_translator.desktop_jobs import plan, apply_session, full_translation


def setUpModule():
    # These fixtures look like real Forge packs; IMBlocker is tested on its own (test_imblocker), never downloaded here.
    stub=patch('mc_zh_tw_translator.imblocker.ensure',return_value=dict(state='unsupported',line=''))
    stub.start();unittest.addModuleCleanup(stub.stop)


class FakeClient:
    """Translates by table and reviews by table; records what was sent."""
    sent=[];fixes={};translations={}
    def __init__(self,*_):pass
    def __enter__(self):return self
    def __exit__(self,*_):pass
    def models(self):return [dict(model='account-model',defaultReasoningEffort='low')]
    def translate(self,payload,model,glossary=None):
        self.sent.append(('translate',payload))
        return dict(translations=[dict(id=r['id'],translation=self.translations.get(r['text'],r['text']),note='') for r in payload])
    def review(self,payload,model,glossary=None):
        self.sent.append(('review',payload))
        return dict(translations=[dict(id=r['id'],verdict='fix' if r['text'] in self.fixes else 'ok',
                                       translation=self.fixes.get(r['text'],r['candidate']),note='依原文') for r in payload])


class Base(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.home=self.root/'app';self.instance=self.pack('第一包')
        FakeClient.sent=[];FakeClient.fixes={};FakeClient.translations={}

    def pack(self,name,en=None,cn=None):
        instance=self.root/name;lang=instance/'kubejs/assets/demo/lang';lang.mkdir(parents=True)
        (instance/'manifest.json').write_text('{"minecraft":{"version":"1.21.1"}}',encoding='utf-8')
        (lang/'en_us.json').write_text(json.dumps(en or {'a':'Gains 20 experience','b':'Lasts 3 seconds','c':'Plain text','d':'Unknown thing'}),encoding='utf-8')
        (lang/'zh_cn.json').write_text(json.dumps(cn or {'a':'获得 10 点经验','b':'持续 3 秒','c':'普通文字'},ensure_ascii=False),encoding='utf-8')
        return instance

    def make_plan(self,instance=None,references=None):
        return plan(instance or self.instance,self.home,lambda *_:None,references=references or ([{},{}],{'sources':['tw','cn']}))

    def written(self,instance=None):
        return json.loads(((instance or self.instance)/'kubejs/assets/demo/lang/zh_tw.json').read_text(encoding='utf-8'))


class AiReviewTests(Base):
    def test_official_colour_word_is_not_a_fruit_name_and_old_output_is_corrected(self):
        en={'item.demo.orange':'Orange','block.demo.orange':'Orange'}
        cn={k:'橙子' for k in en}
        self.instance=self.pack('水果包',en,cn)
        minecraft=self.instance/'kubejs/assets/minecraft/lang';minecraft.mkdir(parents=True)
        (minecraft/'en_us.json').write_text(json.dumps({'item.minecraft.orange_dye':'Orange Dye'}),encoding='utf-8')
        vanilla={'minecraft':{'block.minecraft.banner.base.orange':'橙色','item.minecraft.orange_dye':'橙色染料'},
                 '__terms__':{'orange':'橙色'},'__source__':'fixture'}
        refs=([{},{},vanilla],{'sources':['tw','cn','vanilla']})
        first=self.make_plan(references=refs)
        dye=next(r for r in first['rows'] if r['key']=='item.minecraft.orange_dye')
        self.assertEqual((dye['origin'],dye['proposed']),('official_vanilla','橙色染料'))
        rows=[r for r in first['rows'] if r['key'] in en]
        self.assertEqual([r['proposed'] for r in rows],['橙子','橙子'])
        self.assertTrue(all(r['origin']!='official_vanilla' for r in rows))
        # The old output and its actual provenance, not an author-supplied Traditional translation.
        lang=self.instance/'kubejs/assets/demo/lang/zh_tw.json'
        lang.write_text(json.dumps({k:'橙色' for k in en},ensure_ascii=False),encoding='utf-8')
        old=[dict(r,proposed='橙色',origin='official_vanilla',evidence='Minecraft 官方 zh_tw 譯名') for r in rows]
        jobs.Provenance(self.home,self.instance).record(old)
        repaired=self.make_plan(references=refs)
        rows=[r for r in repaired['rows'] if r['key'] in en]
        self.assertEqual([r['proposed'] for r in rows],['橙子','橙子'])
        self.assertTrue(all(r['changed'] for r in rows))
        # With no suitable source, keep the displayed word but expose the semantic doubt for review.
        (self.instance/'kubejs/assets/demo/lang/zh_cn.json').unlink()
        pending=self.make_plan(references=refs)
        rows=[r for r in pending['rows'] if r['key'] in en]
        self.assertTrue(all(r.get('name_doubt') and not r['changed'] for r in rows))

    def review(self,session):
        return ai.review(session,self.home,'account-model',lambda *_:None,client_factory=FakeClient)

    def test_only_concrete_doubts_are_sent_and_each_verdict_is_recorded(self):
        (self.instance/'kubejs/assets/demo/lang/en_us.json').write_text(json.dumps(
            {'a':'Gains 20 experience','b':'Costs 5 gems','c':'Plain text','e':'Lasts 7 seconds'}),encoding='utf-8')
        (self.instance/'kubejs/assets/demo/lang/zh_cn.json').write_text(json.dumps(
            {'a':'获得 10 点经验','b':'花费 8 颗宝石','c':'普通文字','e':'持续 9 秒'},ensure_ascii=False),encoding='utf-8')
        session=self.make_plan();rows={r['key']:r for r in session['rows']}
        self.assertEqual(sorted(r['key'] for _,r in ai.doubt_rows(session)),['a','b','e'])
        FakeClient.fixes={'Gains 20 experience':'獲得 20 點經驗','Lasts 7 seconds':'持續 70 秒'}  # the second fix is wrong itself
        done=self.review(session)
        self.assertEqual([k for k,_ in FakeClient.sent],['review'])
        sent=FakeClient.sent[0][1]
        self.assertEqual({r['text'] for r in sent},{'Gains 20 experience','Costs 5 gems','Lasts 7 seconds'})
        self.assertEqual(set(sent[0]),{'id','text','candidate','doubt','key','source'})  # nothing else leaves the computer
        # rewritten: an AI translation that remembers what it replaced
        self.assertEqual((rows['a']['origin'],rows['a']['proposed'],rows['a']['previous_origin'],rows['a']['previous_proposed']),
                         ('ai_translation','獲得 20 點經驗','same_source_zh_cn','獲得 10 點經驗'))
        self.assertFalse(jobs.needs_check(rows['a']));self.assertFalse(rows['a'].get('number_doubt'))
        # found correct: the source stays, the review is noted beside it, and it leaves the check list
        self.assertEqual((rows['b']['origin'],rows['b']['ai_review']['verdict'],rows['b']['proposed']),('same_source_zh_cn','ok','花費 8 顆寶石'))
        self.assertFalse(jobs.needs_check(rows['b']))
        # a rewrite that changes the number again is not used and the row stays listed
        self.assertEqual((rows['e']['ai_review']['verdict'],rows['e']['proposed']),('rejected','持續 9 秒'))
        self.assertTrue(jobs.needs_check(rows['e']))
        self.assertNotIn('ai_review',rows['c'])
        self.assertEqual((done['ai_review_status'],done['ai_checked']),('completed',1))
        self.assertEqual(ai.doubt_rows(done),[])  # nothing is sent twice

    def test_names_that_kept_an_english_word_are_listed_and_checked_once(self):
        # VEFV2.7.1: CTOV's own zh_tw names Alpine村莊, and Atmospheric's Kousa Sanctum had become Kousa 聖所 while the
        # mod's blocks say 棶木. Names written in the mod's own zh_tw are only listed and checked, never sent twice.
        en={'structure.demo.alpine':'Alpine Village','structure.demo.kousa_sanctum':'Kousa Sanctum','block.demo.kousa_log':'Kousa Log',
            'structure.demo.plains':'Plains Village','structure.demo.tnt_hut':'TNT Hut'}
        lang=self.instance/'kubejs/assets/demo/lang'
        (lang/'en_us.json').write_text(json.dumps(en),encoding='utf-8');(lang/'zh_cn.json').unlink()
        (lang/'zh_tw.json').write_text(json.dumps({'structure.demo.alpine':'Alpine村莊','structure.demo.kousa_sanctum':'Kousa 聖所',
            'block.demo.kousa_log':'棶木原木','structure.demo.plains':'平原村莊','structure.demo.tnt_hut':'TNT 小屋'},ensure_ascii=False),encoding='utf-8')
        session=self.make_plan();rows={r['key']:r for r in session['rows']}
        self.assertEqual(rows['structure.demo.alpine']['name_doubt'],['名稱留有英文「Alpine」'])
        self.assertIn('同模組的「Kousa Log」譯為「棶木原木」',rows['structure.demo.kousa_sanctum']['issue'])
        self.assertTrue(jobs.needs_check(rows['structure.demo.alpine']))
        # Abbreviations are fine; so is a name with no English left, and names that are not places.
        for key in ('structure.demo.plains','structure.demo.tnt_hut','block.demo.kousa_log'):
            self.assertFalse((rows.get(key) or {}).get('name_doubt'),key)
        self.assertEqual(sorted(r['key'] for _,r in ai.doubt_rows(session)),['structure.demo.alpine','structure.demo.kousa_sanctum'])
        FakeClient.fixes={'Alpine Village':'高山村莊'}
        done=self.review(session)
        alpine={r['key']:r for r in done['rows']}['structure.demo.alpine']
        self.assertEqual((alpine['proposed'],alpine['origin'],alpine['changed'],alpine.get('name_doubt')),('高山村莊','ai_translation',True,None))
        self.assertEqual(ai.doubt_rows(done),[])
        # Kousa 聖所, which AI kept, is not listed or sent again in the next run.
        again={r['key']:r for r in self.make_plan()['rows']}
        self.assertFalse((again.get('structure.demo.kousa_sanctum') or {}).get('name_doubt'))
        self.assertEqual(again['structure.demo.alpine']['proposed'],'高山村莊')  # AI memory, ahead of nothing better

    def test_names_use_the_biome_names_the_map_shows(self):
        # The minimap says 沼澤 and 莽原; CTOV's own zh_tw said 熱帶草原村莊 (Mojang's zh_cn wording, converted).
        en={'structure.demo.savanna_village':'Savanna Village','structure.demo.swamp_hut':'Swamp Shack','structure.demo.hut':'Swamp Hut',
            'structure.demo.quest_grove':'Quest Grove','item.demo.savanna_hat':'Savanna Hat',
            'biome.demo.dark_forest':'Dark Forest','structure.demo.dark_tower':'Dark Forest Tower'}
        lang=self.instance/'kubejs/assets/demo/lang'
        (lang/'en_us.json').write_text(json.dumps(en),encoding='utf-8');(lang/'zh_cn.json').unlink()
        (lang/'zh_tw.json').write_text(json.dumps({'structure.demo.savanna_village':'熱帶草原村莊','structure.demo.swamp_hut':'濕地棚屋','structure.demo.hut':'濕地小屋',
            'structure.demo.quest_grove':'謎題樹叢','item.demo.savanna_hat':'熱帶草原帽',
            'biome.demo.dark_forest':'黑暗森林','structure.demo.dark_tower':'黑暗森林高塔'},ensure_ascii=False),encoding='utf-8')
        vanilla={'minecraft':{'biome.minecraft.savanna':'莽原','biome.minecraft.swamp':'沼澤','biome.minecraft.grove':'雪林','biome.minecraft.dark_forest':'黑森林'},
                 '__terms__':{'savanna':'莽原','swamp':'沼澤','grove':'雪林','dark forest':'黑森林'},'__source__':'test'}
        session=self.make_plan(references=([{},{},vanilla],{'sources':['tw','cn','vanilla']}))
        rows={r['key']:r for r in session['rows']}
        village=rows['structure.demo.savanna_village']
        self.assertEqual((village['proposed'],village['changed']),('莽原村莊',True))
        self.assertTrue(jobs.needs_check(village))
        self.assertEqual(rows['structure.demo.swamp_hut']['name_doubt'],['地圖上的「Swamp」顯示為「沼澤」'])
        self.assertEqual(rows['structure.demo.hut']['proposed'],'沼澤小屋')  # the game's own structure by the same English
        self.assertEqual(sorted(r['key'] for _,r in ai.doubt_rows(session)),['structure.demo.swamp_hut'])
        self.assertNotIn('structure.demo.quest_grove',{k for k,r in rows.items() if r.get('name_doubt')})  # a grove, not the biome
        self.assertFalse((rows.get('item.demo.savanna_hat') or {}).get('changed'))  # only place names
        # The mod's own Dark Forest is 黑暗森林 on its map, so its tower keeps that word.
        self.assertFalse((rows.get('structure.demo.dark_tower') or {}).get('name_doubt'))
        terms=jobs.load_name_terms(session)
        self.assertEqual(terms['swamp'],('Swamp','沼澤'))  # AI gets the map's words too

    def test_two_places_of_one_mod_under_one_name_take_the_mods_simplified_chinese(self):
        # Nature's Spirit's own zh_tw names Cypress Fields and Tropical Woods both 檜木森林; its zh_cn tells them apart.
        en={'biome.demo.cypress_fields':'Cypress Fields','biome.demo.tropical_woods':'Tropical Woods','biome.demo.mystery':'Mystery Woods',
            'structure.demo.arch':'Red Rock Arch','structure.demo.arches':'Red Rock Arches'}
        lang=self.instance/'kubejs/assets/demo/lang'
        (lang/'en_us.json').write_text(json.dumps(en),encoding='utf-8')
        (lang/'zh_cn.json').write_text(json.dumps({'biome.demo.cypress_fields':'柏树原野','biome.demo.tropical_woods':'热带森林'},ensure_ascii=False),encoding='utf-8')
        (lang/'zh_tw.json').write_text(json.dumps({'biome.demo.cypress_fields':'檜木森林','biome.demo.tropical_woods':'檜木森林','biome.demo.mystery':'檜木森林',
                                                   'structure.demo.arch':'紅巖拱門','structure.demo.arches':'紅巖拱門'},ensure_ascii=False),encoding='utf-8')
        rows={r['key']:r for r in self.make_plan()['rows']}
        self.assertEqual((rows['biome.demo.cypress_fields']['proposed'],rows['biome.demo.tropical_woods']['proposed']),('柏樹原野','熱帶森林'))
        self.assertIn('檜木森林',rows['biome.demo.cypress_fields']['issue'])
        self.assertEqual(rows['biome.demo.mystery']['proposed'],'檜木森林')  # no Simplified Chinese of its own: listed for AI
        self.assertTrue(any('也叫「檜木森林」' in n for n in rows['biome.demo.mystery']['name_doubt']))
        # An arch and its group are one place; 巖 is written 岩 as in Taiwan's official zh_tw.
        self.assertEqual((rows['structure.demo.arch']['proposed'],rows['structure.demo.arch'].get('name_doubt')),('紅岩拱門',None))

    def test_the_modpacks_compass_translation_pack_comes_before_earlier_ai_names(self):
        # VEFV2.7.1 loads 探险者指南针结构汉化 v3.1.zip through Paxi: every mod's structure names, decorated as
        # [模組]名稱(English), in the compass's own file. It is read, never written, and beats an earlier AI name.
        import zipfile
        lang=self.instance/'kubejs/assets/demo/lang'
        (lang/'en_us.json').write_text(json.dumps({'structure.demo.small_blimp':'Small Blimp','structure.demo.tower':'Tower'}),encoding='utf-8')
        (lang/'zh_cn.json').unlink()
        packs=self.instance/'config/paxi/resourcepacks';packs.mkdir(parents=True)
        pack=packs/'探险者指南针结构汉化 v3.1.zip'
        with zipfile.ZipFile(pack,'w') as z:
            z.writestr('pack.mcmeta','{}')
            z.writestr('assets/explorerscompass/lang/zh_cn.json',json.dumps({'structure.demo.small_blimp':'[地牢浮现之时]飞艇(Small Blimp)'},ensure_ascii=False))
        FakeClient.translations={'Small Blimp':'小汽艇','Tower':'高塔'}
        session=self.make_plan()
        rows={r['key']:r for r in session['rows']}
        self.assertEqual((rows['structure.demo.small_blimp']['proposed'],rows['structure.demo.small_blimp']['origin']),('飛艇','instance_zh_cn'))
        self.assertFalse([r for r in session['rows'] if r['source'].startswith('config/paxi/')])  # the author's pack is not a target
        before=pack.read_bytes()
        # An AI name written before the pack was read gives way to it in the next run.
        (lang/'zh_tw.json').write_text(json.dumps({'structure.demo.tower':'高塔'},ensure_ascii=False),encoding='utf-8')
        jobs.Provenance(self.home,self.instance.resolve()).record([dict(source=rows['structure.demo.tower']['source'],key='structure.demo.tower',
                                                                        proposed='高塔',en='Tower',origin='ai_translation')])
        with zipfile.ZipFile(pack,'a') as z:
            z.writestr('assets/demo/lang/zh_cn.json',json.dumps({'structure.demo.tower':'瞭望塔'},ensure_ascii=False))
        rows={r['key']:r for r in self.make_plan()['rows']}
        self.assertEqual((rows['structure.demo.tower']['proposed'],rows['structure.demo.tower']['origin']),('瞭望塔','instance_zh_cn'))

    def test_a_name_is_never_taken_from_another_mod_with_the_same_english(self):
        # Society Sunlit Valley 4.2: Small Ships' Cog is a ship (柯克船); Create: Numismatics' Cog is a coin the pack
        # renamed Brass Coin. Naming things alike made the coin 柯克船 in game (2026-11-25).
        import zipfile
        assets=self.instance/'kubejs/assets';(self.instance/'mods').mkdir()
        with zipfile.ZipFile(self.instance/'mods/coins.jar','w') as z:
            z.writestr('META-INF/mods.toml','modLoader="javafml"\n[[mods]]\nmodId="coins"\n')
            z.writestr('assets/coins/lang/en_us.json',json.dumps({'item.coins.cog':'Cog'}))
        # Small Ships' Cog; the pack renamed the coin Brass Coin in KubeJS; a mod whose own zh_cn names Pine Fence badly.
        for ns,en,tw,cn in (('ships',{'item.ships.cog':'Cog','item.ships.pine_fence':'Pine Fence'},{'item.ships.cog':'柯克船','item.ships.pine_fence':'松木柵欄'},None),
                            ('coins',{'item.coins.cog':'Brass Coin'},None,{'item.coins.cog':'黄铜硬币'}),
                            ('trees',{'item.trees.pine_fence':'Pine Fence'},None,{'item.trees.pine_fence':'松树围墙'})):
            lang=assets/ns/'lang';lang.mkdir(parents=True)
            (lang/'en_us.json').write_text(json.dumps(en),encoding='utf-8')
            if tw:(lang/'zh_tw.json').write_text(json.dumps(tw,ensure_ascii=False),encoding='utf-8')
            if cn:(lang/'zh_cn.json').write_text(json.dumps(cn,ensure_ascii=False),encoding='utf-8')
        session=self.make_plan();jobs.prepare_to_apply(session)
        rows={(r['source'].startswith('mods/'),r['key']):r for r in session['rows']}
        coin=rows[(False,'item.coins.cog')];fence=rows[(False,'item.trees.pine_fence')]
        self.assertEqual((coin['proposed'],coin.get('unified_from'),coin.get('name_doubt')),('黃銅硬幣',None,None))
        self.assertEqual(rows[(True,'item.coins.cog')]['proposed'],'黃銅硬幣')  # the mod's own Cog, renamed by the pack
        # Not renamed by the English alone: listed for AI with the other mod's wording.
        self.assertEqual((fence['proposed'],fence['name_doubt']),('松樹圍牆',['其他模組的「Pine Fence」譯為「松木柵欄」']))
        self.assertEqual([r['key'] for _,r in ai.doubt_rows(session) if r['key'].startswith('item.')],['item.trees.pine_fence'])
        terms=jobs.load_name_terms(session)
        self.assertEqual(terms.get('cog'),None)  # AI gets each mod's own Cog
        self.assertEqual(jobs.names_in(jobs.names_for(terms,coin),'one cog'),{'Cog':'黃銅硬幣'})
        # What an earlier version took from the other mod: a renamed name goes back once; any other is kept and listed.
        (assets/'coins/lang/zh_tw.json').write_text(json.dumps({'item.coins.cog':'柯克船'},ensure_ascii=False),encoding='utf-8')
        (assets/'trees/lang/zh_tw.json').write_text(json.dumps({'item.trees.pine_fence':'松木柵欄'},ensure_ascii=False),encoding='utf-8')
        jobs.Provenance(self.home,self.instance.resolve()).record([
            dict(coin,proposed='柯克船',origin='reference_pack_or_cfpa',evidence='reference:para',unified_from='黃銅硬幣'),
            dict(fence,proposed='松木柵欄',origin='existing_zh_tw',unified_from='松樹圍牆')])
        rows={(r['source'].startswith('mods/'),r['key']):r for r in self.make_plan()['rows']}
        coin=rows[(False,'item.coins.cog')];fence=rows[(False,'item.trees.pine_fence')]
        self.assertEqual((coin['proposed'],coin['changed']),('黃銅硬幣',True))
        self.assertIn('先前依其他模組改成「柯克船」',coin['issue'])
        self.assertEqual((fence['proposed'],fence['changed']),('松木柵欄',False))
        self.assertEqual(fence['name_doubt'],['先前依其他模組統一為「松木柵欄」，本模組自己的來源寫作「松樹圍牆」'])

    def test_a_name_whose_zh_tw_and_zh_cn_disagree_is_a_doubt(self):
        # Nature's Spirit: Arid Highlands is 高嶺土 (kaolin) in its zh_tw and 高原旱地 in its zh_cn.
        lang=self.instance/'kubejs/assets/demo/lang'
        (lang/'en_us.json').write_text(json.dumps({'biome.demo.arid':'Arid Highlands','biome.demo.forest':'Redwood Forest'}),encoding='utf-8')
        (lang/'zh_cn.json').write_text(json.dumps({'biome.demo.arid':'高原旱地','biome.demo.forest':'红杉林'},ensure_ascii=False),encoding='utf-8')
        (lang/'zh_tw.json').write_text(json.dumps({'biome.demo.arid':'高嶺土','biome.demo.forest':'紅杉樹林'},ensure_ascii=False),encoding='utf-8')
        session=self.make_plan();rows={r['key']:r for r in session['rows']}
        self.assertEqual(rows['biome.demo.arid']['name_doubt'],['模組簡中寫作「高原旱地」，和繁中意思不同'])
        self.assertFalse((rows.get('biome.demo.forest') or {}).get('name_doubt'))  # the same name, written a little differently
        self.assertEqual([r['key'] for _,r in ai.doubt_rows(session)],['biome.demo.arid'])

    def test_a_compass_mods_names_for_other_mods_come_after_the_modpacks_pack(self):
        # Explorer's Compass's own zh_tw calls Dungeons Arise's Small Blimp 小汽艇; the modpack's pack says 飛艇.
        import zipfile
        jar=self.instance/'mods/compass.jar';jar.parent.mkdir()
        with zipfile.ZipFile(jar,'w') as z:
            z.writestr('META-INF/mods.toml','modLoader="javafml"\n[[mods]]\nmodId="explorerscompass"\n')
            z.writestr('assets/explorerscompass/lang/en_us.json',json.dumps({'structure.arise.small_blimp':'Small Blimp','structure.arise.lich_prison':'Lich Prison'}))
            z.writestr('assets/explorerscompass/lang/zh_tw.json',json.dumps({'structure.arise.small_blimp':'小汽艇','structure.arise.lich_prison':'英雄監獄'},ensure_ascii=False))
        with zipfile.ZipFile(self.instance/'mods/arise.jar','w') as z:
            z.writestr('META-INF/mods.toml','modLoader="javafml"\n[[mods]]\nmodId="arise"\n')
            z.writestr('data/arise/worldgen/structure/small_blimp.json','{}')
        packs=self.instance/'config/paxi/resourcepacks';packs.mkdir(parents=True)
        with zipfile.ZipFile(packs/'compass.zip','w') as z:
            z.writestr('assets/explorerscompass/lang/zh_cn.json',json.dumps({'structure.arise.small_blimp':'[地牢浮现之时]飞艇(Small Blimp)'},ensure_ascii=False))
        rows={r['key']:r for r in self.make_plan()['rows']}
        self.assertEqual(rows['structure.arise.small_blimp']['proposed'],'飛艇')
        self.assertFalse(rows.get('structure.arise.lich_prison',{}).get('changed'))  # nothing better: stays as it is

    def test_names_ai_writes_get_the_same_name_checks(self):
        en={'structure.demo.outpost':'Pillager Outpost Dark Forest'}
        lang=self.instance/'kubejs/assets/demo/lang'
        (lang/'en_us.json').write_text(json.dumps(en),encoding='utf-8');(lang/'zh_cn.json').unlink()
        vanilla={'minecraft':{'biome.minecraft.dark_forest':'黑森林'},'__terms__':{'dark forest':'黑森林'},'__source__':'test'}
        session=self.make_plan(references=([{},{},vanilla],{'sources':['tw','cn','vanilla']}))
        FakeClient.translations={'Pillager Outpost Dark Forest':'黑暗森林掠奪者前哨站'};seen=[]
        class Seeing(FakeClient):
            def translate(inner,payload,model,glossary=None):
                seen.append(glossary);return FakeClient.translate(inner,payload,model,glossary)
        done=ai.supplement(session,self.home,'account-model',lambda *_:None,client_factory=Seeing)
        self.assertEqual(seen[0].get('Dark Forest'),'黑森林')  # AI is told the map's word
        row={r['key']:r for r in done['rows']}['structure.demo.outpost']
        self.assertEqual(row['name_doubt'],['地圖上的「Dark Forest」顯示為「黑森林」'])
        self.assertEqual([r['key'] for _,r in ai.doubt_rows(done)],['structure.demo.outpost'])

    def test_confirmed_rows_are_never_sent(self):
        session=self.make_plan()
        for r in session['rows']:
            if r['key']=='a':r.update(reviewed=True,review_method='user_confirmed_in_ui')
        self.assertEqual(ai.doubt_rows(session),[])
        with self.assertRaisesRegex(ai.BridgeError,'沒有需要 AI 核對'):self.review(session)
        self.assertEqual(FakeClient.sent,[])

    def test_ai_answer_gets_taiwan_minecraft_names(self):
        row=dict(source='mods/a.jar!/assets/a/lang/en_us.json',key='k',current='Netherite Scrap Nugget',en='Netherite Scrap Nugget')
        self.assertTrue(ai.adopt({},row,'Netherite Scrap Nugget',dict(translation='下界合金碎片粒',note=''),'m',jobs))
        self.assertEqual(row['proposed'],'獄髓碎片粒');self.assertIn('台灣用語',row['issue'])

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_mainland_minecraft_names_written_earlier_are_corrected_once(self,_):
        instance=self.pack('舊用語',en={'n':'Nether Portal','e':'Ender Pearl'},cn={'n':'下界传送门','e':'末影珍珠'})
        session=self.make_plan(instance);rows={r['key']:r for r in session['rows']}
        self.assertEqual((rows['n']['proposed'],rows['e']['proposed']),('地獄傳送門','終界珍珠'))  # converted with Taiwan's names
        # What an earlier version wrote, before the Minecraft names were converted.
        rows['n']['proposed']='下界傳送門';rows['e']['proposed']='末影珍珠'
        for r in session['rows']:
            if r['supported'] and r['changed']:r['reviewed']=True
        apply_session(session,self.home,lambda *_:None)
        self.assertEqual(self.written(instance)['n'],'下界傳送門')
        again=self.make_plan(instance);rows={r['key']:r for r in again['rows']}
        self.assertEqual((rows['n']['proposed'],rows['n']['origin'],rows['n'].get('installed')),('地獄傳送門','same_source_zh_cn',None))
        self.assertIn('台灣用語',rows['n']['issue']);self.assertFalse(jobs.needs_check(rows['n']))
        jobs.auto_confirm_safe(again)
        for r in again['rows']:
            if r['supported'] and r['changed'] and not r.get('installed'):r['reviewed']=True
        apply_session(again,self.home,lambda *_:None)
        self.assertEqual(self.written(instance),{'n':'地獄傳送門','e':'終界珍珠'})
        self.assertEqual(jobs.applicable_count(self.make_plan(instance)),0)  # corrected once; later runs change nothing

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_rewrite_of_applied_text_waits_to_be_applied_again(self,_):
        session=self.make_plan()
        for r in session['rows']:
            if r['supported'] and r['changed']:r['reviewed']=True
        session=apply_session(session,self.home,lambda *_:None)
        self.assertEqual(self.written()['a'],'獲得 10 點經驗')
        FakeClient.fixes={'Gains 20 experience':'獲得 20 點經驗'}
        session=self.review(session);row=next(r for r in session['rows'] if r['key']=='a')
        self.assertEqual((row['installed'],row['current'],row['changed']),(False,'獲得 10 點經驗',True))
        self.assertEqual(jobs.applicable_count(session),1)
        self.assertEqual(self.written()['a'],'獲得 10 點經驗')  # AI never writes game files itself
        jobs.auto_confirm_safe(session);apply_session(session,self.home,lambda *_:None)
        self.assertEqual(self.written()['a'],'獲得 20 點經驗')

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    @patch('mc_zh_tw_translator.desktop_jobs.refresh',return_value=([{},{}],{'sources':['tw','cn']}))
    def test_one_click_fills_gaps_then_checks_doubts(self,*_):
        FakeClient.translations={'Unknown thing':'未知的東西'};FakeClient.fixes={'Gains 20 experience':'獲得 20 點經驗'}
        supplement,review=ai.supplement,ai.review
        with patch.object(ai,'supplement',lambda *a,**k:supplement(*a,client_factory=FakeClient,**k)),              patch.object(ai,'review',lambda *a,**k:review(*a,client_factory=FakeClient,**k)):
            result=full_translation(self.instance,self.home,'account-model',lambda *_:None)
        self.assertEqual([k for k,_ in FakeClient.sent],['translate','review'])
        self.assertEqual((result['status'],result['ai_status'],result['ai_review_status']),('installed','completed','completed'))
        self.assertEqual(self.written(),{'a':'獲得 20 點經驗','b':'持續 3 秒','c':'普通文字','d':'未知的東西'})

    def one_click(self,notify=lambda *_:None,cancelled=lambda:False):
        supplement,review=ai.supplement,ai.review
        with patch.object(ai,'supplement',lambda *a,**k:supplement(*a,client_factory=FakeClient,**k)),\
             patch.object(ai,'review',lambda *a,**k:review(*a,client_factory=FakeClient,**k)),\
             patch('mc_zh_tw_translator.desktop_jobs.refresh',return_value=([{},{}],{'sources':['tw','cn']})):
            return full_translation(self.instance,self.home,'account-model',notify,cancelled)

    def batches(self):
        return sorted((self.home/'output').glob('*/原始備份/*/_備份紀錄/manifest.json'))

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_one_click_writes_what_the_sources_give_before_ai_starts(self,_):
        FakeClient.translations={'Unknown thing':'未知的東西'};seen=[]
        class Watching(FakeClient):
            def translate(inner,payload,model,glossary=None):
                seen.append(dict(self.written()));return FakeClient.translate(inner,payload,model,glossary)
        supplement,review=ai.supplement,ai.review;progress=[]
        with patch.object(ai,'supplement',lambda *a,**k:supplement(*a,client_factory=Watching,**k)),\
             patch.object(ai,'review',lambda *a,**k:review(*a,client_factory=FakeClient,**k)),\
             patch('mc_zh_tw_translator.desktop_jobs.refresh',return_value=([{},{}],{'sources':['tw','cn']})):
            result=full_translation(self.instance,self.home,'account-model',lambda value,title,detail='':progress.append((value,title,detail)))
        # The game already had the converted text while AI was still being asked.
        self.assertEqual(seen,[{'a':'獲得 10 點經驗','b':'持續 3 秒','c':'普通文字'}])
        self.assertEqual(self.written()['d'],'未知的東西')
        self.assertEqual((result['status'],result['installed_count'],len(self.batches())),('installed',4,2))
        self.assertTrue(all(r.get('installed') for r in result['rows'] if r['changed'] and r['supported']))
        values=[v for v,*_ in progress]
        self.assertEqual(values,sorted(values));self.assertEqual(values[-1],100)  # the bar never runs backwards
        self.assertTrue(any('已經寫入遊戲' in detail for _,title,detail in progress if title=='AI 補翻中'))

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_ai_can_finish_a_book_page_the_first_write_created(self,_):
        import zipfile
        (self.instance/'mods').mkdir()
        page=lambda name,text:json.dumps(dict(name=name,pages=[dict(type='text',text=text)]),ensure_ascii=False)
        with zipfile.ZipFile(self.instance/'mods/real.jar','w') as z:
            z.writestr('META-INF/neoforge.mods.toml','modLoader="javafml"\n[[mods]]\nmodId="real"\n')
            z.writestr('assets/real/lang/en_us.json','{}')
            z.writestr('assets/real/patchouli_books/guide/en_us/entries/a.json',page('Alpha','Unknown thing'))
            z.writestr('assets/real/patchouli_books/guide/zh_cn/entries/a.json',page('阿尔法','Unknown thing'))
        FakeClient.translations={'Unknown thing':'未知的東西'}
        result=self.one_click()
        self.assertEqual((result['status'],result.get('apply_error'),len(self.batches())),('installed',None,2))
        with zipfile.ZipFile(self.instance/'resourcepacks/MCTranslator-zh_tw.zip') as z:  # mods are never rewritten
            written=json.loads(z.read('assets/real/patchouli_books/guide/zh_tw/entries/a.json'))
        self.assertEqual((written['name'],written['pages'][0]['text']),('阿爾法','未知的東西'))

    def test_a_write_the_game_blocked_is_tried_again_after_ai(self):
        FakeClient.translations={'Unknown thing':'未知的東西'};calls=[]
        def closed(instance):
            calls.append(1)
            if len(calls)==1:raise jobs.GameRunningError('遊戲正在執行')
        with patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed',closed):
            result=self.one_click()
        self.assertEqual((result['status'],result['installed_count'],len(self.batches())),('installed',4,1))
        self.assertNotIn('apply_error',result)
        self.assertEqual(self.written()['d'],'未知的東西')

    def test_a_game_that_stays_open_keeps_everything_for_a_later_retry(self):
        FakeClient.translations={'Unknown thing':'未知的東西'}
        with patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed',side_effect=jobs.GameRunningError('遊戲正在執行')):
            result=self.one_click()
        self.assertEqual((result['status'],result['installed_count'],result['ai_status']),('awaiting_game',0,'completed'))
        self.assertFalse((self.instance/'kubejs/assets/demo/lang/zh_tw.json').exists())
        self.assertEqual(jobs.applicable_count(result),4)
        with patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed'):
            jobs.prepare_to_apply(result);apply_session(result,self.home,lambda *_:None)
        self.assertEqual(self.written()['d'],'未知的東西')

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_stopping_during_ai_keeps_what_was_written(self,_):
        FakeClient.translations={'Unknown thing':'未知的東西'};stop=[]
        class Stopping(FakeClient):
            def translate(inner,payload,model,glossary=None):
                stop.append(1);return FakeClient.translate(inner,payload,model,glossary)
        supplement=ai.supplement
        with patch.object(ai,'supplement',lambda *a,**k:supplement(*a,client_factory=Stopping,**k)),\
             patch('mc_zh_tw_translator.desktop_jobs.refresh',return_value=([{},{}],{'sources':['tw','cn']})):
            result=full_translation(self.instance,self.home,'account-model',lambda *_:None,lambda:bool(stop))
        self.assertEqual((result['status'],result['installed_count'],len(self.batches())),('installed',3,1))
        self.assertNotIn('d',self.written())
        self.assertEqual(jobs.applicable_count(result),1)  # AI's finished row waits in the report

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_gaps_can_be_filled_after_the_batch_was_applied(self,_):
        session=self.make_plan()
        for r in session['rows']:
            if r['supported'] and r['changed']:r['reviewed']=True
        session=apply_session(session,self.home,lambda *_:None)
        FakeClient.translations={'Unknown thing':'未知的東西'}
        session=ai.supplement(session,self.home,'account-model',lambda *_:None,client_factory=FakeClient)
        self.assertEqual(session['ai_status'],'completed');self.assertNotIn('d',self.written())
        jobs.auto_confirm_safe(session);apply_session(session,self.home,lambda *_:None)
        self.assertEqual(self.written()['d'],'未知的東西')


class AiMemoryTests(Base):
    def standalone_languages(self):
        local=self.instance/'config/konkrete/locals/en_us.local'
        local.parent.mkdir(parents=True)
        local.write_text('general.width=Width\n',encoding='utf-8')
        shader=self.instance/'shaderpacks/demo.zip'
        shader.parent.mkdir(parents=True)
        with zipfile.ZipFile(shader,'w') as z:z.writestr('shaders/lang/en_US.lang','option.SHADOW=Shadow Light Multiplier\n')
        return [('instance!/config/konkrete/locals/en_us.local','general.width','Width','寬度'),
                ('shaderpacks/demo.zip!/shaders/lang/en_US.lang','option.SHADOW','Shadow Light Multiplier','陰影光線倍率')]

    def test_standalone_language_answers_survive_original_file_restoration(self):
        specs=self.standalone_languages()
        rows=[dict(source=s,key=k,en=en,kind='language',proposed=zh) for s,k,en,zh in specs]
        jobs.AiMemory(self.home).remember_many(rows,'account-model')
        planned={(r['source'],r['key']):r for r in self.make_plan()['rows']}
        for s,k,en,zh in specs:
            self.assertEqual((planned[s,k]['origin'],planned[s,k]['proposed']),('ai_translation',zh))
            memory=jobs.AiMemory(self.home)
            self.assertIsNone(memory.lookup(s,k,en+' changed'))
            self.assertIsNone(memory.lookup('another/'+s,k,en))

    def test_old_applied_reports_recover_only_safe_scoped_ai_answers(self):
        specs=self.standalone_languages()
        rows=[dict(source=s,key=k,en=en,kind='language',proposed=zh,origin='ai_translation',
                   supported=True,installed=True,ai_model='old') for s,k,en,zh in specs]
        rows += [dict(rows[0],key='unsafe',en='Costs 2 coins',proposed='花費 3 枚硬幣'),
                 dict(rows[0],key='unapplied',installed=False),
                 dict(rows[0],key='reference',origin='existing_zh_tw')]
        report=self.home/'output'/self.instance.name/'報告/old/session.json'
        jobs.write_json(report,dict(instance=str(self.instance),status='installed',rows=rows))
        planned={(r['source'],r['key']):r for r in self.make_plan()['rows']}
        memory=jobs.AiMemory(self.home)
        for s,k,en,zh in specs:self.assertEqual(planned[s,k]['proposed'],zh)
        for key in ('unsafe','unapplied','reference'):
            self.assertIsNone(memory.lookup(specs[0][0],key,'Costs 2 coins' if key=='unsafe' else 'Width'))
        # Another instance's report under the same output name cannot supply answers.
        jobs.write_json(report,dict(instance=str(self.root/'other'),status='installed',rows=[dict(rows[0],key='foreign')]))
        memory.recover_language_reports(self.instance)
        self.assertIsNone(memory.lookup(specs[0][0],'foreign','Width'))
        memory.remember_many([dict(rows[0],proposed='自訂寬度')],'new')
        jobs.write_json(report,dict(instance=str(self.instance),status='installed',rows=rows))
        memory.recover_language_reports(self.instance)
        self.assertEqual(memory.lookup(specs[0][0],specs[0][1],'Width')['text'],'自訂寬度')

    def test_same_sentence_in_another_modpack_is_not_paid_for_twice(self):
        FakeClient.translations={'Unknown thing':'未知的東西'}
        first=ai.supplement(self.make_plan(),self.home,'account-model',lambda *_:None,client_factory=FakeClient)
        self.assertEqual(first['ai_translation'],1)
        second=self.pack('第二包',{'d':'Unknown thing','x':'Another unknown','c':'Plain text'},{'c':'普通文字'})
        rows={r['key']:r for r in self.make_plan(second)['rows']}
        self.assertEqual((rows['d']['origin'],rows['d']['proposed'],rows['d']['ai_reused']),('ai_translation','未知的東西',True))
        self.assertIn('沿用',rows['d']['issue']);self.assertEqual(rows['d']['ai_model'],'account-model')
        self.assertFalse(jobs.needs_check(dict(rows['d'],changed=True)))  # AI origin is preserved, not itself a doubt
        self.assertEqual(rows['x']['origin'],'untranslated')
        self.assertEqual([r['key'] for _,r in ai.pending_rows(dict(rows=list(rows.values())))],['x'])

    def test_every_other_source_comes_before_earlier_ai_work(self):
        jobs.AiMemory(self.home).remember_many([dict(source='instance!/kubejs/assets/demo/lang/en_us.json',key='c',en='Plain text',
                                                     kind='language',proposed='AI 的說法')],'account-model')
        rows={r['key']:r for r in self.make_plan()['rows']}
        self.assertEqual((rows['c']['origin'],rows['c']['proposed']),('same_source_zh_cn','普通文字'))
        changed=self.pack('第三包',{'c':'Plain text, reworded'},{'z':'无关'})
        self.assertEqual({r['key']:r for r in self.make_plan(changed)['rows']}['c']['origin'],'untranslated')  # other English, no reuse

    def test_an_old_answer_that_kept_a_name_is_used_and_asked_again(self):
        # LumyMon (COBBLEVERSE 2026-10-04): 定位 §eMisty§r 道館 came back from memory in every run after names were to be translated.
        memory=jobs.AiMemory(self.home)
        memory.entries[jobs.TranslationMemory.ident('demo','d','Unknown thing')]=dict(text='Unknown 東西',made_at='2026-10-02T22:55:05',model='old')
        jobs.write_json(memory.path,dict(format=1,entries=memory.entries))
        rows={r['key']:r for r in self.make_plan()['rows']}
        self.assertEqual((rows['d']['origin'],rows['d']['proposed'],rows['d']['ai_redo']),('ai_translation','Unknown 東西',['Unknown']))
        FakeClient.translations={'Unknown thing':'未知的東西'}
        done={r['key']:r for r in ai.supplement(dict(self.make_plan(),rows=list(rows.values())),self.home,'account-model',lambda *_:None,client_factory=FakeClient)['rows']}
        self.assertEqual(done['d']['proposed'],'未知的東西')
        again={r['key']:r for r in self.make_plan()['rows']}['d']
        self.assertEqual((again['proposed'],again.get('ai_redo')),('未知的東西',None))  # the new answer is remembered; not asked a third time


class ConfirmManyTests(Base):
    def test_batch_can_be_undone_and_gives_back_what_it_replaced(self):
        memory=jobs.TranslationMemory(self.home);memory.remember('demo','a','Alpha','舊的確認','s')
        memory.remember_many([('demo','a','Alpha','新的確認','s'),('demo','b','Beta','乙','s')],batch='batch-1')
        self.assertEqual((jobs.TranslationMemory(self.home).lookup('demo','a','Alpha'),memory.lookup('demo','b','Beta')),('新的確認','乙'))
        self.assertEqual(jobs.TranslationMemory(self.home).forget_batch('batch-1'),2)
        again=jobs.TranslationMemory(self.home)
        self.assertEqual((again.lookup('demo','a','Alpha'),again.lookup('demo','b','Beta')),('舊的確認',None))

    def test_report_confirms_what_is_listed_and_can_take_it_back(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        from mc_zh_tw_translator.desktop import MainWindow
        app=QApplication.instance() or QApplication([])
        window=MainWindow(self.home);window.session=self.make_plan();window.navigate(1)
        window.search.setText('seconds');window.reset_table()
        self.assertEqual(window.confirm_all_btn.text(),'確認目前列出的全部（1 筆）')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes) as ask,patch.object(QMessageBox,'information'):
            window.confirm_listed()
        self.assertIn('1 筆',ask.call_args[0][2])
        rows={r['key']:r for r in window.session['rows']}
        self.assertEqual((rows['b']['review_method'],rows['a'].get('review_method')),('user_confirmed_batch',None))
        self.assertEqual(jobs.TranslationMemory(self.home).lookup('demo','b','Lasts 3 seconds'),'持續 3 秒')
        self.assertFalse(window.undo_confirm_btn.isHidden())
        # The next modpack uses the confirmed text first.
        other=self.pack('第四包',{'b':'Lasts 3 seconds'},{'b':'别的说法 3 秒'})
        self.assertEqual({r['key']:r for r in self.make_plan(other)['rows']}['b']['origin'],'translation_memory')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes),patch.object(QMessageBox,'information'):
            window.undo_confirm_listed()
        self.assertIsNone(jobs.TranslationMemory(self.home).lookup('demo','b','Lasts 3 seconds'))
        self.assertIsNone(rows['b']['review_method']);self.assertTrue(window.undo_confirm_btn.isHidden())
        window.search.setText('');window.set_filter('all')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.No) as ask:window.confirm_listed()
        self.assertIn('3 筆',ask.call_args[0][2])  # gaps and kept-as-is rows are never part of it
        self.assertIsNone(jobs.TranslationMemory(self.home).lookup('demo','c','Plain text'))  # declined: nothing saved
        window.close()


class RepeatedTextTests(Base):
    """The same text in the same file is asked once, so it costs less and is worded the same way."""
    def supplement(self,session):
        return ai.supplement(session,self.home,'account-model',lambda *_:None,client_factory=FakeClient)

    def test_same_text_in_one_file_is_sent_once_and_shared(self):
        instance=self.pack('重複包',{'form.a':'base form','form.b':'base form','form.c':'base form','other':'Unknown thing'},{'z':'无关'})
        FakeClient.translations={'base form':'基礎形態','Unknown thing':'未知的東西'}
        session=self.supplement(self.make_plan(instance));rows={r['key']:r for r in session['rows']}
        sent=[r['text'] for kind,payload in FakeClient.sent for r in payload]
        self.assertEqual(sorted(sent),['Unknown thing','base form'])
        self.assertEqual({rows[k]['proposed'] for k in ('form.a','form.b','form.c')},{'基礎形態'})
        self.assertEqual({rows[k]['origin'] for k in ('form.a','form.b','form.c')},{'ai_translation'})
        self.assertNotIn('相同的原文',rows['form.a']['issue']);self.assertIn('相同的原文',rows['form.b']['issue'])
        self.assertEqual((session['ai_status'],session['ai_translation']),('completed',4))
        self.assertEqual(ai.pending_rows(session),[])
        self.assertFalse(any(r.get('reviewed') for r in rows.values()))  # shared answers are still AI work to check
        # Each key is remembered, so the next modpack reuses all three without asking.
        again=self.pack('重複包二',{'form.a':'base form','form.c':'base form'},{'z':'无关'})
        reused={r['key']:r for r in self.make_plan(again)['rows']}
        self.assertEqual((reused['form.a']['proposed'],reused['form.c']['ai_reused']),('基礎形態',True))

    def test_same_text_in_another_mod_is_asked_separately(self):
        instance=self.pack('兩個模組',{'a':'Odd gadget'},{'z':'无关'})
        other=instance/'kubejs/assets/second/lang';other.mkdir(parents=True)
        (other/'en_us.json').write_text(json.dumps({'a':'Odd gadget'}),encoding='utf-8')
        FakeClient.translations={'Odd gadget':'怪東西'}
        session=self.supplement(self.make_plan(instance))
        sent=[(r['text'],r['source']) for kind,payload in FakeClient.sent for r in payload]
        self.assertEqual(len(sent),2);self.assertEqual(len({source for _,source in sent}),2)
        self.assertEqual(session['ai_translation'],2)

    def test_rejected_answer_is_not_used_for_the_repeats_either(self):
        instance=self.pack('數值包',{'a':'Costs 5 gems','b':'Costs 5 gems'},{'z':'无关'})
        FakeClient.translations={'Costs 5 gems':'花費 8 顆寶石'}
        session=self.supplement(self.make_plan(instance));rows={r['key']:r for r in session['rows']}
        for key in ('a','b'):
            self.assertEqual(rows[key]['origin'],'untranslated');self.assertIn('改動了數值',rows[key]['issue'])
            self.assertEqual(rows[key]['ai_rejected']['text'],'花費 8 顆寶石')
        self.assertEqual((session['ai_translation'],ai.pending_rows(session)),(0,[]))
        # Asked once more in the same run, then left alone.
        self.assertEqual([r['text'] for kind,payload in FakeClient.sent for r in payload],['Costs 5 gems','Costs 5 gems'])


class RejectedAnswerTests(Base):
    """An AI answer the checks turn down is kept for the user and asked once more, told what was wrong."""
    def supplement(self,session):
        return ai.supplement(session,self.home,'account-model',lambda *_:None,client_factory=FakeClient)

    def test_a_wrong_line_count_is_laid_out_again_without_asking_twice(self):
        instance=self.pack('換行包',{'desc':'Line one.\nLine two.\nLine three.'},{'z':'无关'})
        FakeClient.translations={'Line one.\nLine two.\nLine three.':'第一行。第二行。\n第三行。'}
        session=self.supplement(self.make_plan(instance))
        [(_,[sent])]=FakeClient.sent
        self.assertEqual(sent['lines'],'2')
        row=next(r for r in session['rows'] if r['key']=='desc')
        self.assertEqual((row['origin'],row['proposed']),('ai_translation','第一行。\n第二行。\n第三行。'))
        self.assertIn('自動調整換行',row['issue']);self.assertNotIn('ai_rejected',row)

    def test_a_dropped_code_is_retried_once_with_the_reason_and_the_codes(self):
        instance=self.pack('代碼包',{'desc':'Hold §6Shift§r to run.'},{'z':'无关'})
        answers=iter(['按住 Shift 奔跑。','按住§6 Shift §r奔跑。'])
        class Retrying(FakeClient):
            def translate(self,payload,model,glossary=None):
                self.sent.append(('translate',payload))
                return dict(translations=[dict(id=r['id'],translation=next(answers),note='') for r in payload])
        session=ai.supplement(self.make_plan(instance),self.home,'account-model',lambda *_:None,client_factory=Retrying)
        first,second=[payload[0] for _,payload in FakeClient.sent]
        self.assertEqual(first['codes'],['§6','§r']);self.assertNotIn('previous',first)
        self.assertEqual(second['previous'],'按住 Shift 奔跑。')
        row=next(r for r in session['rows'] if r['key']=='desc')
        self.assertEqual((row['origin'],row['proposed'],row['ai_retried']),('ai_translation','按住§6 Shift §r奔跑。',True))

    def test_second_rejection_is_final_and_the_answer_stays_visible(self):
        instance=self.pack('代碼包二',{'desc':'Hold §6Shift§r.'},{'z':'无关'})
        FakeClient.translations={'Hold §6Shift§r.':'按住 Shift。'}
        session=self.supplement(self.make_plan(instance));row=next(r for r in session['rows'] if r['key']=='desc')
        self.assertEqual(len(FakeClient.sent),2)
        self.assertEqual((row['origin'],row['ai_rejected']['text'],row['ai_rejected']['reason']),('untranslated','按住 Shift。','format'))
        self.assertIn('已再試一次',row['issue'])
        self.assertEqual(ai.pending_rows(session),[]);self.assertEqual(len(ai.asked_rows(session)),1)

    def test_reports_from_before_the_retry_are_asked_once_more(self):
        instance=self.pack('舊報告',{'a':'Costs 5 gems'},{'z':'无关'})
        session=self.make_plan(instance);row=next(r for r in session['rows'] if r['key']=='a')
        row.update(ai_attempted=True,issue=ai.REJECTED['number'])  # what v0.8 left behind
        self.assertEqual(len(ai.pending_rows(session)),1)
        FakeClient.translations={'Costs 5 gems':'花費 5 顆寶石'}
        session=self.supplement(session);row=next(r for r in session['rows'] if r['key']=='a')
        self.assertEqual(FakeClient.sent[0][1][0]['problem'],'上次的譯文沒有通過檢查：'+ai.REJECTED['number'])
        self.assertEqual((row['origin'],row['proposed']),('ai_translation','花費 5 顆寶石'))

    def test_kept_english_is_not_asked_again(self):
        instance=self.pack('專名包',{'a':'Totemus'},{'z':'无关'})
        session=self.supplement(self.make_plan(instance))  # the fake keeps English it has no entry for
        row=next(r for r in session['rows'] if r['key']=='a')
        self.assertEqual(len(FakeClient.sent),1)
        # Listed under 無需翻譯 with AI's reason, not as missing text, and remembered for later runs.
        self.assertEqual(row['origin'],'keep_original');self.assertIn('AI 判斷保留原文',row['evidence'])
        self.assertEqual(ai.pending_rows(session),[])
        later=next(r for r in self.make_plan(instance)['rows'] if r['key']=='a')
        self.assertEqual(later['origin'],'keep_original');self.assertIn('AI 判斷保留原文',later['evidence'])

    def test_added_or_reordered_numbers(self):
        self.assertTrue(jobs.added_numbers('Costs 5 gems','花費 5 或 10 顆寶石'))
        self.assertEqual(jobs.added_numbers('Level 2 needs 10 XP','需要 10 經驗才到 2 級'),'')
        self.assertEqual(jobs.number_doubt('Level 2 needs 10 XP','需要 10 經驗才到 2 級'),'')
        self.assertEqual(jobs.added_numbers('Stores 10k FE','儲存 1萬 FE'),'')


class SameKeyTests(Base):
    """A modpack can hold one key in the mod, in a bundled language pack and in KubeJS assets."""
    MOD='mods/real.jar!/assets/real/lang/en_us.json'
    PACK='config/openloader/packs/cfpa.zip!/assets/real/lang/zh_cn.json'
    KUBEJS='instance!/kubejs/assets/real/lang/zh_cn.json'

    def layered(self,name,en,mod_cn=None,pack_cn=None,kubejs_cn=None,mod_tw=None):
        import zipfile
        instance=self.root/name;(instance/'mods').mkdir(parents=True)
        (instance/'manifest.json').write_text('{"minecraft":{"version":"1.21.1"}}',encoding='utf-8')
        with zipfile.ZipFile(instance/'mods/real.jar','w') as z:
            z.writestr('META-INF/neoforge.mods.toml','modLoader="javafml"\n[[mods]]\nmodId="real"\n')
            z.writestr('assets/real/lang/en_us.json',json.dumps(en))
            if mod_cn:z.writestr('assets/real/lang/zh_cn.json',json.dumps(mod_cn,ensure_ascii=False))
            if mod_tw:z.writestr('assets/real/lang/zh_tw.json',json.dumps(mod_tw,ensure_ascii=False))
        if pack_cn:
            packs=instance/'config/openloader/packs';packs.mkdir(parents=True)
            with zipfile.ZipFile(packs/'cfpa.zip','w') as z:
                z.writestr('pack.mcmeta','{"pack":{"pack_format":34,"description":"x"}}')
                z.writestr('assets/real/lang/zh_cn.json',json.dumps(pack_cn,ensure_ascii=False))
        if kubejs_cn:
            lang=instance/'kubejs/assets/real/lang';lang.mkdir(parents=True)
            (lang/'zh_cn.json').write_text(json.dumps(kubejs_cn,ensure_ascii=False),encoding='utf-8')
        return instance

    def rows(self,session):
        return {(r['source'],r['key']):r for r in session['rows']}

    def test_reference_without_english_to_compare_is_not_a_match(self):
        instance=self.layered('比對包',{'a':'Battery Upgrade Tier 1','b':'Fuel Upgrade'},
                              pack_cn={'a':'升级：电池，等级1','b':'升级：燃料','c':'只有中文的句子'})
        tw={'real':{'a':'電池升級 T1','b':'舊的燃料升級','c':'沒有英文的參考'},
            '__pairs__':{'real':{'a':[('電池升級 T1','Battery Upgrade Tier 1')],'b':[('舊的燃料升級','Fuel Booster')]}}}
        rows=self.rows(self.make_plan(instance,([tw,{}],{'sources':['tw','cn']})))
        a=rows[(self.PACK,'a')]
        # The pack has no English of its own; the installed mod's English confirms the reference.
        self.assertEqual((a['origin'],a['proposed'],a['issue'],a['en_ref'],a['en']),
                         ('reference_pack_or_cfpa','電池升級 T1','','Battery Upgrade Tier 1',None))
        self.assertFalse(jobs.needs_check(a))
        # Written for other English: the converted Chinese comes first.
        self.assertEqual((rows[(self.PACK,'b')]['origin'],rows[(self.PACK,'b')]['proposed']),('same_source_zh_cn','升級：燃料'))
        # No English anywhere: the reference is not taken as confirmed.
        self.assertEqual((rows[(self.PACK,'c')]['origin'],rows[(self.PACK,'c')]['proposed']),('same_source_zh_cn','只有中文的句子'))
        self.assertNotIn('en_ref',rows[(self.PACK,'c')])

    def test_reference_mainland_wording_is_corrected_and_listed(self):
        # ModsTranslationPack had 設置 for cloth-config's Config and replaced the mod's own correct 設定.
        instance=self.layered('參考用語',{'config':'Config'},mod_tw={'config':'設定'})
        tw={'real':{'config':'設置'},'__pairs__':{'real':{'config':[('設置','Config')]}}}
        row=next(r for r in self.make_plan(instance,([tw,{}],{'sources':['tw','cn']}))['rows'] if r['key']=='config')
        self.assertEqual((row['origin'],row['proposed'],row['changed']),('reference_pack_or_cfpa','設定',False))

    def test_mod_chinese_with_other_numbers_stays_and_is_listed(self):
        # Chloride's own Chinese says 15 seconds where its English says 30.
        instance=self.layered('數字不同',{'fps':'Shows the 30 second average FPS'},mod_tw={'fps':'顯示前15秒內的平均幀率'})
        row=next(r for r in self.make_plan(instance)['rows'] if r['key']=='fps')
        self.assertEqual((row['origin'],row['proposed'],row['changed']),('existing_zh_tw','顯示前15秒內的平均幀率',False))
        self.assertTrue(row['number_doubt']);self.assertIn('數值和原文不同',row['issue']);self.assertTrue(jobs.needs_check(row))

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_chinese_written_by_people_keeps_its_own_line_breaks(self,_):
        en={'maxim':'Hot oil is splashed on\nwhile keeping the fish tender.\nPacked with spiciness.'}
        instance=self.layered('作者換行',en,mod_cn={'maxim':'热油一泼香气迸发，鱼肉鲜嫩麻辣超入味'})
        session=self.make_plan(instance);row=next(r for r in session['rows'] if r['key']=='maxim')
        # The author wrote one line; breaking it into the English three lines cut 麻辣 in two.
        self.assertEqual((row['proposed'],row['own_lines']),('熱油一潑香氣迸發，魚肉鮮嫩麻辣超入味',True))
        jobs.auto_confirm_safe(session);self.assertTrue(row['reviewed'])
        # What an earlier version wrote, broken into three lines, comes back to the author's single line once.
        row['proposed']='熱油一潑香氣迸發，\n魚肉鮮嫩麻\n辣超入味';row.pop('own_lines')
        apply_session(session,self.home,lambda *_:None)
        again=self.make_plan(instance);row=next(r for r in again['rows'] if r['key']=='maxim')
        self.assertEqual(row['proposed'],'熱油一潑香氣迸發，魚肉鮮嫩麻辣超入味');self.assertIn('換行',row['issue'])
        jobs.auto_confirm_safe(again);apply_session(again,self.home,lambda *_:None)
        self.assertEqual(jobs.applicable_count(self.make_plan(instance)),0)

    def test_unconfirmed_reference_is_used_last_and_listed_for_checking(self):
        instance=self.layered('只有參考',{'x':'Other','gone':'Gone thing'})
        tw={'real':{'gone':'沒有英文的參考'}}  # the reference holds no English for this key
        session=self.make_plan(instance,([tw,{}],{'sources':['tw','cn']}))
        row=next(r for r in session['rows'] if r['key']=='gone')
        self.assertEqual((row['origin'],row['proposed']),('stale_reference','沒有英文的參考'))
        self.assertIn('沒有英文可以比對',row['issue']);self.assertTrue(jobs.needs_check(row))
        self.assertEqual(jobs.row_category(row),'version_ref')

    def test_every_file_of_a_key_gets_the_same_translation(self):
        instance=self.layered('三層包',{'a':'To Wither Or Not','b':'Catacomb'},mod_cn={'a':'生存还是凋零','b':'墓穴'},
                              pack_cn={'a':'生存还是凋零⋯⋯','b':'墓穴'},kubejs_cn={'a':'凋零，还是不凋零','b':'地下墓窟'})
        session=self.make_plan(instance);rows=self.rows(session)
        for key,text in (('a','凋零，還是不凋零'),('b','地下墓窟')):
            found={source:rows[(source,key)]['proposed'] for source in (self.MOD,self.PACK,self.KUBEJS)}
            self.assertEqual(set(found.values()),{text},found)  # the modpack's own wording, in all three
        self.assertEqual(rows[(self.KUBEJS,'a')]['origin'],'same_source_zh_cn')
        self.assertEqual(rows[(self.MOD,'a')]['origin'],'instance_zh_cn')

    def test_people_written_taiwan_chinese_of_the_mod_is_not_hidden_by_an_override(self):
        instance=self.layered('繁中包',{'a':'Settings'},mod_tw={'a':'設定'},pack_cn={'a':'设置选项'})
        session=self.make_plan(instance);rows=self.rows(session)
        self.assertFalse(rows[(self.MOD,'a')]['changed'])  # nothing to change in the mod; listed beside the file that follows it
        pack=rows[(self.PACK,'a')]
        self.assertEqual((pack['proposed'],pack['origin'],pack['same_key_as']),('設定','existing_zh_tw',self.MOD))
        self.assertEqual(session['same_key_count'],1)

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_naming_things_alike_reaches_every_file_and_a_second_run_writes_nothing(self,_):
        import zipfile
        instance=self.layered('統一包',{'item.real.palm_log':'Palm Log','item.real.other':'Other thing'},
                              mod_cn={'item.real.palm_log':'棕榈原木','item.real.other':'其他东西'})
        lang=instance/'kubejs/assets/real/lang';lang.mkdir(parents=True)
        (lang/'zh_tw.json').write_text(json.dumps({'item.real.palm_log':'棕櫚原木'},ensure_ascii=False),encoding='utf-8')
        with zipfile.ZipFile(instance/'mods/trees.jar','w') as z:
            z.writestr('META-INF/neoforge.mods.toml','modLoader="javafml"\n[[mods]]\nmodId="trees"\n')
            z.writestr('assets/trees/lang/en_us.json',json.dumps({'item.trees.palm_log':'Palm Log'}))
        tw={'trees':{'item.trees.palm_log':'棕櫚木原木'},'__pairs__':{'trees':{'item.trees.palm_log':[('棕櫚木原木','Palm Log')]}}}
        def one_click():
            with patch('mc_zh_tw_translator.desktop_jobs.refresh',return_value=([tw,{}],{'sources':['tw','cn']})):
                return full_translation(instance,self.home,None,lambda *_:None)
        def in_mod():  # what the game shows for the mod: the translation resource pack
            with zipfile.ZipFile(instance/'resourcepacks/MCTranslator-zh_tw.zip') as z:return json.loads(z.read('assets/real/lang/zh_tw.json'))['item.real.palm_log']
        first=one_click()
        in_kubejs=lambda:json.loads((lang/'zh_tw.json').read_text(encoding='utf-8'))['item.real.palm_log']
        # Another mod's name of the same English is not this mod's (AGENTS.md; Small Ships' Cog is a ship, Numismatics' a
        # coin): the modpack's own wording reaches the mod and the file that overrides it.
        self.assertEqual((first['status'],in_mod(),in_kubejs()),('installed','棕櫚原木','棕櫚原木'))
        files={p:p.read_bytes() for p in instance.rglob('*') if p.is_file()};batches=len(list((self.home/'output').glob('*/原始備份/*')))
        again=one_click()
        self.assertEqual(jobs.applicable_count(again),0)
        self.assertEqual({p:p.read_bytes() for p in instance.rglob('*') if p.is_file()},files)
        self.assertEqual(len(list((self.home/'output').glob('*/原始備份/*'))),batches)

    def test_what_the_user_confirmed_for_the_mod_also_applies_to_the_override(self):
        instance=self.layered('記憶包',{'a':'Direwolf'},mod_cn={'a':'恐狼'},pack_cn={'a':'冰原狼'})
        jobs.TranslationMemory(self.home).remember('real','a','Direwolf','牙狼','test')
        rows=self.rows(self.make_plan(instance))
        self.assertEqual({rows[(s,'a')]['proposed'] for s in (self.MOD,self.PACK)},{'牙狼'})
        self.assertEqual({rows[(s,'a')]['origin'] for s in (self.MOD,self.PACK)},{'translation_memory'})

    def test_chinese_with_other_parameters_than_the_installed_english_is_refused(self):
        instance=self.layered('參數包',{'a':'Divide by %s?','b':'Costs 5 gems'},pack_cn={'a':'§c除以§f8吗？','b':'花费 8 颗宝石'})
        rows=self.rows(self.make_plan(instance))
        self.assertEqual(rows[(self.PACK,'a')]['origin'],'untranslated')
        # a number that differs from the installed English is listed, as it is for rows with their own English
        self.assertIn('數值和原文不同',rows[(self.PACK,'b')]['issue']);self.assertTrue(jobs.needs_check(rows[(self.PACK,'b')]))

    def test_modpack_renamed_text_keeps_its_own_wording(self):
        instance=self.layered('改名包',{'a':'Iron Sword'},mod_cn={'a':'铁剑'})
        lang=instance/'kubejs/assets/real/lang';lang.mkdir(parents=True)
        (lang/'en_us.json').write_text(json.dumps({'a':'Hero Blade'}),encoding='utf-8')
        (lang/'zh_cn.json').write_text(json.dumps({'a':'英雄之刃'},ensure_ascii=False),encoding='utf-8')
        tw={'real':{'a':'鐵製長劍'},'__pairs__':{'real':{'a':[('鐵製長劍','Iron Sword')]}}}
        rows={(r['source'].split('!/')[0],r['key']):r for r in self.make_plan(instance,([tw,{}],{'sources':['tw','cn']}))['rows']}
        renamed=rows[('instance','a')]
        self.assertEqual((renamed['proposed'],renamed['renamed']),('英雄之刃',True))  # not the name of the mod's English
        self.assertEqual(rows[('mods/real.jar','a')]['proposed'],'鐵製長劍')

    def test_renamed_text_reuses_memory_for_its_exact_english_only(self):
        instance=self.layered('改名記憶',{'a':'Diamond','b':'Diamond'})
        lang=instance/'kubejs/assets/real/lang';lang.mkdir(parents=True)
        (lang/'en_us.json').write_text(json.dumps({'a':'Iridium','b':'Iridium'}),encoding='utf-8')
        jobs.AiMemory(self.home).remember_many([
            dict(source='instance!/kubejs/assets/real/lang/en_us.json',key='a',en='Iridium',kind='language',proposed='銥'),
            dict(source=self.MOD,key='b',en='Diamond',kind='language',proposed='鑽石')],'account-model')
        rows={r['key']:r for r in self.make_plan(instance)['rows'] if r['source'].startswith('instance!/kubejs')}
        self.assertEqual((rows['a']['proposed'],rows['a']['origin'],rows['a']['renamed']),('銥','ai_translation',True))
        self.assertEqual(rows['b']['origin'],'untranslated')

    def test_differing_ai_answers_for_one_key_become_one_and_confirmed_rows_stay(self):
        row=lambda source,zh,origin='ai_translation',**more:dict(source=source,key='a',kind='language',en='Odd gadget',current=None,
                                                                  proposed=zh,origin=origin,supported=True,changed=True,reviewed=False,**more)
        rows=[row(self.MOD,'怪東西'),row('instance!/kubejs/assets/real/lang/en_us.json','奇怪的裝置'),
              row('config/openloader/packs/x.zip!/assets/real/lang/en_us.json','第三種')]
        self.assertEqual(jobs.unify_same_key(rows),2)
        self.assertEqual({r['proposed'] for r in rows},{'奇怪的裝置'})  # the file the game reads first
        rows=[row(self.MOD,'怪東西'),row('instance!/kubejs/assets/real/lang/en_us.json','我的譯法','manual',review_method='user_confirmed_in_ui'),
              row('config/openloader/packs/x.zip!/assets/real/lang/en_us.json','另一個我的譯法','manual',review_method='user_confirmed_in_ui')]
        self.assertEqual(jobs.unify_same_key(rows),1)  # the unconfirmed row follows; what the user wrote is never replaced
        self.assertEqual([r['proposed'] for r in rows],['我的譯法','我的譯法','另一個我的譯法'])


class QuestTests(Base):
    """FTB Quests text lives in config/ftbquests/quests/lang/<locale>.snbt; the game shows zh_tw.snbt."""
    EN = ('{\n\tchapter.A1.title: "&lFirst Steps"\n\tquest.B2.title: "Chop a tree"\n'
          '\tquest.B2.quest_desc: [\n\t\t"Collect &6some wood&r."\n\t\t""\n\t\t"{image:demo:textures/a.png width:50 height:50}"\n'
          '\t\t"{ \\"text\\": \\"Open the guide\\", \\"underlined\\": true, \\"clickEvent\\": { \\"action\\": \\"change_page\\", \\"value\\": \\"C3\\" } }"\n\t]\n'
          '\tquest.D4.quest_desc: [\n\t\t"First line"\n\t\t"Second line"\n\t]\n}\n')
    CN = ('{\n\tchapter.A1.title: "&l第一步"\n\tquest.B2.title: "砍一棵树"\n'
          '\tquest.B2.quest_desc: [\n\t\t"收集&6一些木头&r。"\n\t\t""\n\t\t"{image:demo:textures/a.png width:50 height:50}"\n'
          '\t\t"{ \\"text\\": \\"打开指南\\", \\"underlined\\": true, \\"clickEvent\\": { \\"action\\": \\"change_page\\", \\"value\\": \\"C3\\" } }"\n\t]\n'
          '\tquest.D4.quest_desc: [\n\t\t"只有一行"\n\t]\n}\n')

    def setUp(self):
        super().setUp()
        self.lang=self.instance/'config/ftbquests/quests/lang';self.lang.mkdir(parents=True)
        (self.lang/'en_us.snbt').write_text(self.EN,encoding='utf-8')
        (self.lang/'zh_cn.snbt').write_text(self.CN,encoding='utf-8')

    def one_click(self):
        supplement=ai.supplement
        with patch.object(ai,'supplement',lambda *a,**k:supplement(*a,client_factory=FakeClient,**k)),\
             patch('mc_zh_tw_translator.desktop_jobs.refresh',return_value=([{},{}],{'sources':['tw','cn']})):
            return full_translation(self.instance,self.home,'account-model',lambda *_:None)

    def quest_rows(self,session):
        return {r['key']:r for r in session['rows'] if 'ftbquests' in r['source']}

    def test_every_quest_line_is_read_and_lines_that_do_not_line_up_are_not_matched(self):
        rows=self.quest_rows(self.make_plan())
        self.assertEqual((rows['chapter.A1.title']['proposed'],rows['chapter.A1.title']['origin']),('&l第一步','same_source_zh_cn'))
        self.assertEqual(rows['quest.B2.quest_desc[0]']['proposed'],'收集&6一些木頭&r。')
        self.assertEqual(rows['quest.B2.quest_desc[3]']['proposed'],
                         '{ "text": "開啟指南", "underlined": true, "clickEvent": { "action": "change_page", "value": "C3" } }')
        self.assertEqual(rows['quest.B2.quest_desc[2]']['origin'],'keep_original')  # an image line stays as it is
        # The Chinese description has one line where the English has two: no line is matched to the wrong one.
        self.assertEqual({rows[k]['origin'] for k in ('quest.D4.quest_desc[0]','quest.D4.quest_desc[1]')},{'untranslated'})
        self.assertTrue(all(r['supported'] for r in rows.values()))

    @patch('mc_zh_tw_translator.desktop_jobs.ensure_game_closed')
    def test_quests_are_written_as_zh_tw_with_the_english_layout_and_a_rerun_writes_nothing(self,_):
        from mc_zh_tw_translator import quest_lang
        FakeClient.translations={'First line':'第一行','Second line':'第二行'}
        result=self.one_click()
        self.assertEqual(result['status'],'installed')
        tw=quest_lang.parse((self.lang/'zh_tw.snbt').read_text(encoding='utf-8'))
        self.assertEqual(tw['chapter.A1.title'],'&l第一步')
        self.assertEqual(tw['quest.B2.quest_desc'][:3],['收集&6一些木頭&r。','','{image:demo:textures/a.png width:50 height:50}'])
        self.assertEqual(tw['quest.D4.quest_desc'],['第一行','第二行'])  # AI's lines replaced the English the first write held
        self.assertEqual((self.lang/'en_us.snbt').read_text(encoding='utf-8'),self.EN)  # the English file is never changed
        files={p:p.read_bytes() for p in self.instance.rglob('*') if p.is_file()};batches=len(self.batches())
        FakeClient.sent=[]
        again=self.one_click()
        self.assertEqual(jobs.applicable_count(again),0);self.assertEqual(FakeClient.sent,[])  # AI memory, not asked again
        self.assertEqual({p:p.read_bytes() for p in self.instance.rglob('*') if p.is_file()},files)
        self.assertEqual(len(self.batches()),batches)

    def batches(self):
        return sorted((self.home/'output').glob('*/原始備份/*/_備份紀錄/manifest.json'))

    def test_link_lines_keep_their_target_and_colour_codes_are_counted(self):
        link='{ "text": "Open", "clickEvent": { "action": "change_page", "value": "C3" } }'
        self.assertTrue(jobs.validate_text(link,'{ "text": "開啟", "clickEvent": { "action": "change_page", "value": "C3" } }'))
        self.assertFalse(jobs.validate_text(link,'{ "text": "開啟", "clickEvent": { "action": "change_page", "value": "X" } }'))
        self.assertFalse(jobs.validate_text(link,'開啟'))
        self.assertFalse(jobs.validate_text('&6Gold&r','金'))
        self.assertTrue(jobs.validate_text('&6Gold&r','&6金&r'))
        self.assertTrue(jobs.validate_text('Q&A','問與答'))  # an ordinary ampersand is not a code
        self.assertIn('&6',jobs.format_problem('&6Gold&r','金&r'))


class LineBreakTests(unittest.TestCase):
    def test_line_breaks_follow_the_original_and_nothing_else_changes(self):
        fit=jobs.fit_lines
        self.assertEqual(fit('Tries to automatically pick\nthe cape based on the\nelement\'s player name.','嘗試根據元素的玩家名稱\n自動選擇披風。').count('\n'),2)
        self.assertEqual(fit('One.\n\nTwo.','一。二。'),'一。\n\n二。')  # a blank line of the original stays blank
        self.assertEqual(fit('A\nB\nC','甲乙丙丁戊己庚辛').replace('\n',''),'甲乙丙丁戊己庚辛')
        self.assertEqual(fit('Short line','一\n二'),'一二')  # breaks the original does not have are removed
        kept=fit('Hold §6Shift§r and\nuse %s now','按住§6Shift§r並立刻使用%s')
        self.assertTrue(jobs.validate_text('Hold §6Shift§r and\nuse %s now',kept))
        self.assertNotIn('§\n',kept);self.assertNotIn('%\n',kept)
        self.assertEqual(fit('Hold §6Shift§r\nnow','按住 Shift'),'按住 Shift')  # a missing code is not something line breaks can fix

    def test_translation_memory_scope_of_quest_lines(self):
        self.assertEqual(jobs.lang_namespace('instance!/config/ftbquests/quests/lang/en_us.snbt'),jobs.QUEST_NAMESPACE)
        self.assertEqual(jobs.lang_namespace('mods/a.jar!/assets/demo/lang/en_us.json'),'demo')

    def test_quest_file_is_read_strictly(self):
        from mc_zh_tw_translator import quest_lang
        table=quest_lang.parse('{\n\ta.title: "He said \\"hi\\""\n\t"odd key": [\n\t\t"x"\n\t]\n}\n')
        self.assertEqual(table,{'a.title':'He said "hi"','odd key':['x']})
        self.assertEqual(quest_lang.parse(quest_lang.dump(quest_lang.flatten(table),table)),table)
        for bad in ('{ a: 1 }','{ a: "x" a: "y" }','{ a: { b: "x" } }','{ a: "x"','a: "x"'):
            with self.assertRaises(ValueError):quest_lang.parse(bad)


class CodeCheckTests(unittest.TestCase):
    """Real answers from the owner's Tensura report that an over-strict check turned down (v0.10.0)."""
    def test_good_translations_with_rearranged_codes_are_accepted(self):
        ok=[('§8Applies a Mark to the target when shot with the §7Royal Bow','§8以§7皇家弓§8射中目標時，會對其施加標記'),
            ('§6I §6will §6walk §6to §6the §6end §6with §6all §6your §6wills...\n§eNo §ematter §ethe §ecost.',
             '§6我§6將§6帶著§6你§6所有§6的§6意志§6一同§6走§6向終點……\n§e無§e論§e代§e價§e為§e何。'),
            ('Draining $(aura) from the world is called $(thing)Aura Imbalance$() - and it has effects.',
             '從世界中抽取$(aura)或向其中添加更多$(aura)，稱為$(thing)靈氣失衡$()，這會帶來影響。'),
            ('$(item)Soulstrider\'s tools$() have $(thing)abilities$() unlike $(thing)netherite$() ones. See $(l:items/sky_tools)Sky tools$().',
             '$(item)靈魂行者工具$()擁有$(thing)特殊能力$()，有別於下界合金工具。請見$(l:items/sky_tools)尋天者工具$()。')]
        for original,value in ok:self.assertTrue(jobs.validate_text(original,value),value)

    def test_what_matters_is_still_refused(self):
        bad=[('Hold §6Shift§r to run','按住 Shift 奔跑'),               # a colour that disappears
             ('Press $(k:use) to open','按下使用鍵開啟'),              # a keybind macro
             ('See $(l:items/a)A$()','請見 A'),                        # a link
             ('Page {0} of {1}','第 {0} 頁'),                          # an argument
             ('§aGreen','§c綠色'),                                     # another colour
             ('Removed %d players from %s','已移除 %s 位玩家')]          # a parameter lost
        for original,value in bad:self.assertFalse(jobs.validate_text(original,jobs.repair(original,value)),value)

    def test_parameters_are_numbered_for_chinese_word_order(self):
        self.assertEqual(jobs.repair('Removed %d players from %s','已從 %s 移除 %d 位玩家'),'已從 %2$s 移除 %1$d 位玩家')
        self.assertTrue(jobs.validate_text('Removed %d players from %s','已從 %2$s 移除 %1$d 位玩家'))
        self.assertEqual(jobs.repair('%s gave %s to %s','%s把%s給了%s'),'%s把%s給了%s')  # same order: unchanged
        self.assertEqual(jobs.index_placeholders('%s and %s','%s 和 %d'),'%s 和 %d')      # not the same parameters: left alone

    def test_answers_kept_in_a_report_are_taken_without_asking_ai_again(self):
        rows=[dict(source='mods/y.jar!/assets/yigd/lang/en_us.json',key='a',en='Removed %d players from %s',current=None,origin='untranslated',
                   supported=True,kind='language',proposed='Removed %d players from %s',
                   ai_rejected=dict(reason='format',text='已從 %s 移除 %d 位玩家',model='m')),
              dict(source='mods/y.jar!/assets/yigd/lang/en_us.json',key='b',en='Costs 5 gems',current=None,origin='untranslated',
                   supported=True,kind='language',proposed='Costs 5 gems',ai_rejected=dict(reason='number',text='花費 8 顆寶石',model='m'))]
        session=dict(rows=rows)
        self.assertEqual(jobs.readopt_rejected(session),1)
        self.assertEqual((rows[0]['origin'],rows[0]['proposed']),('ai_translation','已從 %2$s 移除 %1$d 位玩家'))
        self.assertEqual(rows[1]['origin'],'untranslated')  # a changed number still waits for the user

    def test_month_names_are_numbers_once_translated(self):
        en="Holiday Trees generate during December and January, only if 'always' is false"
        self.assertEqual(jobs.added_numbers(en,'節日樹在 12 月和 1 月期間生成，僅在 always 為 false 時'),'')
        self.assertEqual(jobs.number_doubt(en,'節日樹在 12 月和 1 月期間生成'),'')
        self.assertTrue(jobs.number_doubt(en,'節日樹在 11 月和 1 月期間生成'))  # a wrong month is still caught
        self.assertEqual(jobs.numbers_in('May cause lag'),[])                     # the verb "may" is not a month
        self.assertEqual(jobs.numbers_in('Starts in May, ends May 5'),['5','5','5'])
        # An answer the old check turned down for a month is taken when the report is opened again
        row=dict(source='mods/a.jar!/assets/aether/lang/en_us.json',key='k',en=en,current=None,origin='untranslated',supported=True,
                 kind='language',proposed=en,ai_rejected=dict(reason='number',text='節日樹在 12 月和 1 月期間生成，僅在 always 為 false 時',model='m'))
        self.assertEqual(jobs.readopt_rejected(dict(rows=[row])),1)
        self.assertEqual(row['origin'],'ai_translation')

    def test_start_page_and_report_filters_judge_every_row_the_same_way(self):
        lang='mods/a.jar!/assets/a/lang/en_us.json'
        rows=[dict(kind='language',source=lang,key='done',en='A',current=None,proposed='甲',origin='ai_translation',supported=True,changed=True,installed=True,shown=True),
              dict(kind='language',source=lang,key='gap',en='B',current=None,proposed='B',origin='untranslated',supported=True),
              dict(kind='class_display',source='mods/a.jar!/A.class',key='1',current='Hi',proposed='Hi',origin='untranslated',supported=False),
              # translated, but in a place of the mod no resource pack reaches: English in game
              dict(kind='language',source='mods/a.jar!/other/a/lang/en_us.json',key='odd',en='C',current=None,proposed='丙',origin='ai_translation',supported=True,changed=True),
              dict(kind='language',source=lang,key='lost',en='D',current=None,proposed='丁',origin='ai_translation',supported=True,changed=True,installed=True,shown=False),
              dict(kind='language',source=lang,key='wait',en='E',current=None,proposed='戊',origin='ai_translation',supported=True,changed=True),
              dict(kind='class_candidate',source='mods/a.jar!/B.class',key='2',current='x',proposed='x',origin='untranslated',supported=False)]
        session=dict(rows=rows,instance='',already_chinese=0)
        with unittest.mock.patch.object(jobs,'session_curseforge',return_value=True):
            cov=jobs.coverage(session);groups=collections.Counter(jobs.categories(session))
        self.assertEqual((cov['missing'],cov['unwritable'],cov['unconfirmed'],cov['waiting']),(1,2,1,1))
        self.assertEqual((groups['missing'],groups['held'],groups['unshown']),(cov['missing'],cov['unwritable'],cov['unconfirmed']))
        # 還缺中文 = the untranslated filters plus what is translated and waits to be written
        self.assertEqual(cov['total']-cov['done'],groups['missing']+groups['held']+groups['unshown']+cov['waiting'])
        self.assertEqual(groups['context'],cov['candidates'])

    def test_program_text_curseforge_puts_back_has_its_own_group(self):
        self.assertEqual(jobs.row_category(dict(kind='class_display',supported=False,origin='untranslated')),'held')
        self.assertEqual(jobs.row_category(dict(kind='class_candidate',supported=False,origin='untranslated')),'context')


if __name__=='__main__':unittest.main()
