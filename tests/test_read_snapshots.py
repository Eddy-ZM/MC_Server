"""Read-cache concurrency tests; no panel, game, network or production files."""
import threading
import time
import unittest

from read_snapshots import BoundedReadSnapshots


class ReadSnapshotTests(unittest.TestCase):
    def cache(self,**kwargs):
        cache=BoundedReadSnapshots(**kwargs)
        self.addCleanup(cache.close)
        return cache

    def blocking(self, value=None):
        entered=threading.Event();release=threading.Event();calls=[]
        self.addCleanup(release.set)
        def produce():
            calls.append(threading.get_ident());entered.set()
            release.wait(30)  # Can exceed the HTTP timeout; readers must not wait.
            return value
        return produce,entered,release,calls

    def settled(self,cache,key):
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            result=cache.get(key,lambda:self.fail('unexpected duplicate producer'),wait_timeout=.01,max_age=1000)
            if not result['refreshing']:return result
            time.sleep(.001)
        self.fail('background read did not settle')

    def test_blocked_read_is_bounded_and_never_fans_out(self):
        now=[0.];cache=self.cache(clock=lambda:now[0])
        producer,entered,release,calls=self.blocking({'safe':1})
        start=time.monotonic();first=cache.get(('status','standard'),producer,wait_timeout=.02)
        self.assertLess(time.monotonic()-start,.25)
        self.assertTrue(entered.wait(1));self.assertTrue(first['pending']);self.assertTrue(first['refreshing'])
        now[0]=11.  # A producer older than ten seconds still gets only one job.
        for _ in range(40):
            start=time.monotonic();result=cache.get(('status','standard'),producer,wait_timeout=0)
            self.assertLess(time.monotonic()-start,.1);self.assertTrue(result['pending'])
        self.assertEqual(len(calls),1)
        self.assertNotEqual(calls[0],threading.get_ident())
        release.set();self.assertEqual(self.settled(cache,('status','standard'))['value'],{'safe':1})

    def test_success_is_detached_from_producer_and_each_consumer_and_role(self):
        cache=self.cache();source={'players':[{'name':'OnlyAdmin'}]};thread_ids=[]
        def produce():thread_ids.append(threading.get_ident());return source
        first=cache.get(('status','admin'),produce)
        self.assertFalse(first['pending']);self.assertFalse(first['failed'])
        source['players'][0]['name']='changed producer'
        first['value']['players'].clear()
        second=cache.get(('status','admin'),produce)
        self.assertEqual(second['value'],{'players':[{'name':'OnlyAdmin'}]})
        standard=cache.get(('status','standard'),lambda:{'players':[]})
        self.assertEqual(standard['value'],{'players':[]})
        self.assertEqual(len(thread_ids),1);self.assertNotEqual(thread_ids[0],threading.get_ident())

    def test_stale_baseline_returns_within_budget_during_blocked_refresh(self):
        now=[0.];cache=self.cache(clock=lambda:now[0]);cache.get('key',lambda:{'v':1})
        now[0]=3.;producer,entered,release,calls=self.blocking({'v':2})
        start=time.monotonic();result=cache.get('key',producer,wait_timeout=.02)
        self.assertLess(time.monotonic()-start,.15)
        self.assertEqual(result['value'],{'v':1});self.assertFalse(result['pending'])
        self.assertTrue(result['refreshing']);self.assertEqual(result['age_seconds'],3.)
        self.assertTrue(entered.wait(1));release.set()
        self.assertEqual(self.settled(cache,'key')['value'],{'v':2})

    def test_warm_refresh_completing_within_budget_returns_current_value(self):
        now=[0.];cache=self.cache(clock=lambda:now[0])
        self.assertEqual(cache.get('key',lambda:{'v':1})['value'],{'v':1})
        now[0]=3.;threads=[]
        def current():threads.append(threading.get_ident());return {'v':2}
        start=time.monotonic();result=cache.get('key',current,wait_timeout=.25)
        self.assertLess(time.monotonic()-start,.4)
        self.assertEqual(result['value'],{'v':2});self.assertFalse(result['refreshing'])
        self.assertEqual(result['age_seconds'],0.)
        self.assertNotEqual(threads[0],threading.get_ident())

    def test_error_keeps_last_good_and_does_not_expose_exception(self):
        now=[0.];cache=self.cache(clock=lambda:now[0]);cache.get('key',lambda:{'v':1})
        now[0]=3.;calls=[]
        def fail():calls.append(1);raise OSError('PRIVATE password=must-never-leak')
        cache.get('key',fail);result=self.settled(cache,'key')
        self.assertEqual(result['value'],{'v':1});self.assertTrue(result['failed'])
        self.assertFalse(result['pending']);self.assertNotIn('PRIVATE',str(result))
        for _ in range(10):self.assertTrue(cache.get('key',fail)['failed'])
        self.assertEqual(len(calls),1)
        now[0]=6.;cache.get('key',lambda:{'v':2})
        recovered=self.settled(cache,'key');self.assertFalse(recovered['failed']);self.assertEqual(recovered['value'],{'v':2})

    def test_invalidation_discards_old_completion_and_keeps_baseline(self):
        cache=self.cache();cache.get('key',lambda:{'v':'baseline'})
        producer,entered,release,calls=self.blocking({'v':'invalid old refresh'})
        cache.invalidate('key');cache.get('key',producer,wait_timeout=0)
        self.assertTrue(entered.wait(1));cache.invalidate('key');release.set()
        # Wait for the old worker without scheduling a replacement on get.
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            with cache._lock:active=cache._entries['key'].token is not None
            if not active:break
            time.sleep(.001)
        newer,new_entered,new_release,new_calls=self.blocking({'v':'new generation'})
        result=cache.get('key',newer,wait_timeout=0)
        self.assertEqual(result['value'],{'v':'baseline'});self.assertTrue(result['refreshing'])
        self.assertTrue(new_entered.wait(1));new_release.set()
        self.assertEqual(self.settled(cache,'key')['value'],{'v':'new generation'})
        self.assertEqual(len(calls),1);self.assertEqual(len(new_calls),1)

    def test_worker_and_key_capacity_remain_bounded(self):
        cache=self.cache(max_workers=2,max_keys=3)
        entered=threading.Condition();release=threading.Event();active=[0];peak=[0];started=[]
        self.addCleanup(release.set)
        def produce(value):
            with entered:
                active[0]+=1;peak[0]=max(peak[0],active[0]);started.append(value);entered.notify_all()
            release.wait(30)
            with entered:active[0]-=1
            return value
        for key in range(3):self.assertTrue(cache.get(key,lambda key=key:produce(key),wait_timeout=0)['pending'])
        with entered:self.assertTrue(entered.wait_for(lambda:len(started)==2,timeout=1))
        result=cache.get(3,lambda:produce(3),wait_timeout=0)
        self.assertTrue(result['pending']);self.assertTrue(result['failed']);self.assertFalse(result['refreshing'])
        self.assertEqual(len(cache._entries),3);self.assertEqual(len(started),2)
        release.set()
        for key in range(3):self.settled(cache,key)
        self.assertLessEqual(peak[0],2);self.assertNotIn(3,started)
        self.assertEqual(cache.get(3,lambda:3)['value'],3)
        self.assertNotIn(0,cache._entries)
        self.assertEqual(len(cache._entries),3)

    def test_invalidation_during_warm_completion_never_labels_baseline_fresh(self):
        cache=self.cache()
        cache.get('key',lambda:{'v':'baseline'})
        cache.invalidate('key')
        def obsolete():
            # A successful POST can expire this exact in-flight generation.
            cache.invalidate('key')
            return {'v':'discarded old generation'}
        result=cache.get('key',obsolete)
        self.assertEqual(result['value'],{'v':'baseline'})
        self.assertFalse(result['pending'])
        self.assertTrue(result['refreshing'])
        self.assertEqual(cache.get('key',lambda:{'v':'current'})['value'],{'v':'current'})

    def test_lru_reuses_idle_keys_without_evicting_active_or_replaying_old_values(self):
        cache=self.cache(max_workers=1,max_keys=2)
        cache.get('replaceable',lambda:{'v':'old'})
        producer,entered,release,calls=self.blocking({'v':'active'})
        cache.get('active',producer,wait_timeout=0);self.assertTrue(entered.wait(1))
        result=cache.get('new',lambda:{'v':'new'},wait_timeout=0)
        self.assertTrue(result['pending']);self.assertNotIn('replaceable',cache._entries)
        self.assertIn('active',cache._entries)
        # Both slots are now in-flight; reusing the old key cannot evict either.
        blocked=cache.get('replaceable',lambda:{'v':'replacement'},wait_timeout=0)
        self.assertTrue(blocked['failed']);self.assertTrue(blocked['pending'])
        release.set();self.settled(cache,'active');self.settled(cache,'new')
        result=cache.get('replaceable',lambda:{'v':'replacement'})
        self.assertEqual(result['value'],{'v':'replacement'})
        self.assertEqual(cache.get('replaceable',lambda:self.fail('duplicate'))['value'],{'v':'replacement'})
        self.assertEqual(len(calls),1);self.assertEqual(len(cache._entries),2)

    def test_cold_failure_and_invalidate_all_are_safe(self):
        cache=self.cache()
        def fail():raise ValueError('private')
        result=cache.get(None,fail)
        self.assertTrue(result['pending']);self.assertTrue(result['failed']);self.assertIsNone(result['value'])
        cache.get(('other',1),lambda:[1]);cache.invalidate()
        self.assertEqual(cache.get(None,lambda:'repaired')['value'],'repaired')
        self.assertIn(cache.get(('other',1),lambda:[2])['value'],([1],[2]))
        self.assertEqual(self.settled(cache,('other',1))['value'],[2])

    def test_concurrent_cold_readers_share_one_background_job(self):
        cache=self.cache();producer,entered,release,calls=self.blocking({'v':1})
        results=[];start=threading.Barrier(13)
        def read():
            start.wait(2)
            results.append(cache.get(('shared',1),producer,wait_timeout=.02))
        readers=[threading.Thread(target=read) for _ in range(12)]
        for reader in readers:reader.start()
        start.wait(2)
        for reader in readers:
            reader.join(1);self.assertFalse(reader.is_alive())
        self.assertTrue(entered.is_set());self.assertEqual(len(calls),1)
        self.assertEqual(len(results),12);self.assertTrue(all(item['pending'] for item in results))
        release.set();self.assertEqual(self.settled(cache,('shared',1))['value'],{'v':1})

    def test_cold_invalidation_never_publishes_invalidated_first_result(self):
        cache=self.cache();producer,entered,release,calls=self.blocking({'private':'old'})
        cache.get('cold',producer,wait_timeout=0);self.assertTrue(entered.wait(1))
        cache.invalidate('cold');release.set()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            with cache._lock:active=cache._entries['cold'].token is not None
            if not active:break
            time.sleep(.001)
        newer,new_entered,new_release,new_calls=self.blocking({'v':'current'})
        result=cache.get('cold',newer,wait_timeout=0)
        self.assertIsNone(result['value']);self.assertTrue(result['pending'])
        self.assertTrue(new_entered.wait(1));new_release.set()
        self.assertEqual(self.settled(cache,'cold')['value'],{'v':'current'})

    def test_close_releases_waiters_without_running_producers_on_reader(self):
        cache=self.cache(max_workers=1,max_keys=2)
        producer,entered,release,calls=self.blocking(1)
        cache.get('first',producer,wait_timeout=0);self.assertTrue(entered.wait(1))
        queued_calls=[];cache.get('second',lambda:queued_calls.append(1),wait_timeout=0)
        cache.close(wait=False)
        self.assertTrue(cache.get('new',lambda:self.fail('closed producer ran'))['failed'])
        release.set()
        self.assertEqual(queued_calls,[])

    def test_unhashable_keys_and_invalid_durations_are_rejected(self):
        cache=self.cache()
        with self.assertRaises(TypeError):cache.get([],lambda:1)
        with self.assertRaises(ValueError):cache.get('key',lambda:1,max_age=float('nan'))
        with self.assertRaises(ValueError):cache.get('key',lambda:1,wait_timeout=-1)


if __name__=='__main__':unittest.main()
