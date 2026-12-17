import asyncio
import datetime
import enum
import logging
import threading

from looselycoupled import configuration
from looselycoupled import module


logger = logging.getLogger(__name__)
cfg = configuration.get_config()


class ModuleHousekeeping(module.Module):

    async def initialize(self):
        """Initialize module"""
        # housekeeping.check_interval: How often housekeeping is to be done (in minutes)
        cfg.set_item_default('housekeeping.check_interval', 5)
        self.check_interval = cfg.get_item('housekeeping.check_interval') * 60
        # housekeeping.max_age: last modification more than n hours ago
        cfg.set_item_default('housekeeping.max_age', 24)
        self.max_age = cfg.get_item('housekeeping.max_age')

    async def do_housekeeping(self, metadata):
        """Housekeeping tasks to be done"""
        logger.debug(f'Running housekeeping...')
        items = await self.exec_task('ldap.search', filter='(objectClass=person)', attributes=['modifyTimestamp'])
        # Filter all DNs not in an organizational unit (by two means to make sure to not accidently delete too much)
        num_commata = self.ldap_base.count(',')
        if num_commata <= 1:
            raise ValueError('Unexpected low number of commata')
        items = { k: v for k, v in items.items() if k.count(',') > num_commata + 1}
        num_items = len(items)
        items = { k: v for k, v in items.items() if 'ou=' in k.removesuffix(',' + self.ldap_base)}
        if len(items) != num_items:
            raise ValueError('Two ways of doing things should not change results')
        # Only get items with old enough modification time
        now = datetime.datetime.now(datetime.timezone.utc)
        time_threshold = now - datetime.timedelta(hours=self.max_age)
        items = { k: v for k, v in items.items() if v['modifyTimestamp'] < time_threshold}
        # Delete no longer required users
        for dn in items.keys():
            logger.info(f'Scheduling deletion of user [{dn}] for housekeeping...')
            await self.enqueue_task('ldap.delete_user', dn=dn)

    async def run(self, metadata):
        """Runs the module, may actively initiate new tasks/events"""
        self.ldap_base = await self.exec_task('ldap.get_base')
        next_check = 0
        while not self.event_no_longer_active.is_set():
            if next_check <= 0:
                next_check = self.check_interval
                await self.do_housekeeping(metadata)
            else:
                await asyncio.sleep(1)
                next_check -= 1


module_class = ModuleHousekeeping
