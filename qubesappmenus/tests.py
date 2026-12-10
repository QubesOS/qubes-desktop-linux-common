#!/usr/bin/python3
# coding=utf-8
# pylint: skip-file
#
# The Qubes OS Project, http://www.qubes-os.org
#
# Copyright (C) 2016  Marek Marczykowski-Górecki
#                               <marmarek@invisiblethingslab.com>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301,
# USA.

import asyncio
import io
import os
import shutil
import tempfile
import sys
import types

import unittest
import unittest.mock

import logging
import importlib.resources
import qubesappmenus
import qubesappmenus.receive

try:
    import qubesappmenusext
except ModuleNotFoundError as e:
    if e.name.split('.')[0] != 'qubes':
        raise
    qubes_module = types.ModuleType('qubes')
    qubes_ext_module = types.ModuleType('qubes.ext')
    qubes_utils_module = types.ModuleType('qubes.utils')

    def handler(*events, **kwargs):
        # Record the events like qubes.ext.handler(), the tests deliver
        # events to the handlers registered for them.
        def decorator(func):
            func.ha_events = events
            return func
        return decorator

    qubes_ext_module.handler = handler
    qubes_ext_module.Extension = object
    qubes_utils_module.sanitize_stderr_for_log = lambda stderr: stderr
    qubes_module.ext = qubes_ext_module
    sys.modules['qubes'] = qubes_module
    sys.modules['qubes.ext'] = qubes_ext_module
    sys.modules['qubes.utils'] = qubes_utils_module
    import qubesappmenusext

class Label(object):
    def __init__(self, index, color, name):
        self.index = index
        self.color = color
        self.name = name
        self.icon = name + '.png'

class TestApp(object):
    labels = {1: Label(1, '0xcc0000', 'red')}

    def __init__(self):
        self.domains = {}

class TestVMM(object):
    offline_mode = False

class TestAppmenusExtApp(object):
    vmm = TestVMM()

class TestFeatures(dict):

    def __init__(self, vm, **kwargs) -> None:
        self.vm = vm
        super().__init__(**kwargs)

    def check_with_template(self, feature, default=None):
        if feature in self:
            return self[feature]
        if hasattr(self.vm, 'template'):
            return self.vm.template.features.check_with_template(feature,
                default)
        else:
            return default

class TestVM(object):
    # pylint: disable=too-few-public-methods
    app = TestApp()

    def __init__(self, name, klass, **kwargs):
        self.running = False
        self.is_template = False
        self.template_for_dispvms=False
        self.name = name
        self.klass = klass
        self.log = logging.getLogger('qubesappmenus.tests')
        self.features = TestFeatures(self)
        for k, v in kwargs.items():
            setattr(self, k, v)

    def is_running(self):
        return self.running

    def __str__(self):
        return self.name

    @property
    def icon(self):
        raw_icon_name = 'red'
        if self.klass == 'TemplateVM':
            return 'templatevm-' + raw_icon_name
        if self.klass == 'DispVM':
            return 'dispvm-' + raw_icon_name
        if self.features.get('servicevm', False):
            return 'servicevm-' + raw_icon_name
        return 'appvm-' + raw_icon_name

class TestAppmenusExtVM(object):
    # pylint: disable=too-few-public-methods
    app = TestAppmenusExtApp()

    def __init__(self, template_for_dispvms=False,
            appmenus_dispvm=False, klass='AppVM', auto_cleanup=False):
        self.name = 'test-ext-vm'
        self.klass = klass
        if klass == 'DispVM':
            self.auto_cleanup = auto_cleanup
        self.guivm = 'dom0'
        self.template_for_dispvms = template_for_dispvms
        self.features = TestFeatures(self)
        if appmenus_dispvm:
            self.features['appmenus-dispvm'] = '1'

# Events of a disposable started with "qvm-run --dispvm" and of a preloaded
# one, as qubes.vm.dispvm.DispVM fires them: the features of the disposable
# template are copied after domain-init, and a preloaded disposable is
# "internal" until it is used.
DISPVM_EVENTS = (
    ('domain-init', {}),
    ('domain-feature-set:menu-items',
        {'feature': 'menu-items', 'value': 'xterm.desktop'}),
    ('domain-create-on-disk', {}),
    ('domain-remove-from-disk', {}),
)
PRELOADED_DISPVM_EVENTS = (
    ('domain-init', {}),
    ('domain-feature-set:menu-items',
        {'feature': 'menu-items', 'value': 'xterm.desktop'}),
    ('domain-feature-set:internal', {'feature': 'internal', 'value': True}),
    ('domain-create-on-disk', {}),
    ('domain-feature-delete:internal', {'feature': 'internal'}),
    ('domain-remove-from-disk', {}),
)
LABEL_SET_EVENTS = (
    ('property-set:label', {'name': 'label', 'newvalue': 'red'}),
)
GUIVM_SET_EVENTS = (
    ('property-set:guivm',
        {'name': 'guivm', 'newvalue': 'sys-gui', 'oldvalue': 'dom0'}),
)

VMPREFIX = 'test-'

class TC_00_Appmenus(unittest.TestCase):
    """Unittests for appmenus, theoretically runnable from git checkout"""
    def setUp(self):
        self.maxDiff = None
        super(TC_00_Appmenus, self).setUp()
        vmname = VMPREFIX + 'standalone'
        self.standalone = TestVM(
            name=vmname,
            klass='StandaloneVM',
            updateable=True,
        )
        vmname = VMPREFIX + 'template'
        self.template = TestVM(
            name=vmname,
            klass='TemplateVM',
            updateable=True,
        )
        vmname = VMPREFIX + 'vm'
        self.appvm = TestVM(
            name=vmname,
            klass='AppVM',
            template=self.template,
            updateable=False,
        )
        self.app = TestApp()
        self.ext = qubesappmenus.Appmenus()
        self.basedir_obj = tempfile.TemporaryDirectory()
        self.basedir = self.basedir_obj.name
        self.basedir_patch = unittest.mock.patch('qubesappmenus.basedir',
            self.basedir)
        self.basedir_patch.start()

    def _make_desktop_name(self, vm, appmenu_basename):
        return os.path.join(self.ext.appmenus_dir(vm),
                            self.ext.desktop_name(vm, appmenu_basename))

    def tearDown(self):
        self.basedir_patch.stop()
        self.basedir_obj.cleanup()
        super(TC_00_Appmenus, self).tearDown()

    def assertPathExists(self, path):
        if not os.path.exists(path):
            self.fail("Path {} does not exist".format(path))

    def assertPathNotExists(self, path):
        if os.path.exists(path):
            self.fail("Path {} exists while it should not".format(path))

    def assertUpdateScheduled(self, callback, should_schedule):
        ext = qubesappmenusext.AppmenusExtension()
        collect_done_tasks = unittest.mock.Mock()
        update_appmenus = unittest.mock.Mock(return_value='update-task')
        with unittest.mock.patch.object(ext, 'collect_done_tasks',
                collect_done_tasks), \
                unittest.mock.patch.object(ext, 'update_appmenus',
                    update_appmenus), \
                unittest.mock.patch('asyncio.ensure_future') as ensure_future:
            callback(ext)
        if should_schedule:
            collect_done_tasks.assert_called_once()
            update_appmenus.assert_called_once()
            ensure_future.assert_called_once_with('update-task')
        else:
            collect_done_tasks.assert_not_called()
            update_appmenus.assert_not_called()
            ensure_future.assert_not_called()

    @staticmethod
    def count_menu_calls(ext, vm, events):
        """Deliver *events* of *vm* to the extension handlers registered for
        them, as qubesd does; return the number of menu updates and removals
        started"""
        update_appmenus = unittest.mock.AsyncMock()
        remove_appmenus = unittest.mock.AsyncMock()

        async def deliver_events():
            for event, kwargs in events:
                for func in vars(type(ext)).values():
                    if event in getattr(func, 'ha_events', ()):
                        result = func(ext, vm, event, **kwargs)
                        if asyncio.iscoroutine(result):
                            await result
            await ext.collect_pending_tasks(vm)

        with unittest.mock.patch.object(ext, 'update_appmenus',
                update_appmenus), \
                unittest.mock.patch.object(ext, 'remove_appmenus',
                    remove_appmenus):
            # not asyncio.run(): it unsets the thread's event loop, which
            # core-admin's tests keep using when run in the same process
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(deliver_events())
            finally:
                loop.close()
        return update_appmenus.call_count, remove_appmenus.call_count

    def test_000_appmenus_ext_auto_cleanup_dispvm_not_updated(self):
        # qvm-appmenus creates no menu entries for such disposable, do not
        # make a new disposable wait for it; the removals stay, they also
        # delete what qvm-sync-appmenus stored for it
        for name, events, removals in (('disposable', DISPVM_EVENTS, 1),
                ('preloaded', PRELOADED_DISPVM_EVENTS, 2),
                ('label', LABEL_SET_EVENTS, 0),
                ('guivm', GUIVM_SET_EVENTS, 1)):
            with self.subTest(name):
                ext = qubesappmenusext.AppmenusExtension()
                vm = TestAppmenusExtVM(klass='DispVM', auto_cleanup=True)
                updates, removed = self.count_menu_calls(ext, vm, events)
                self.assertEqual(updates, 0)
                self.assertEqual(removed, removals)

    def test_000_appmenus_ext_named_dispvm_updated(self):
        for klass in ('DispVM', 'AppVM'):
            for name, events, calls in (('lifecycle', DISPVM_EVENTS, (2, 1)),
                    ('label', LABEL_SET_EVENTS, (1, 0)),
                    ('guivm', GUIVM_SET_EVENTS, (1, 1))):
                with self.subTest(klass=klass, events=name):
                    ext = qubesappmenusext.AppmenusExtension()
                    vm = TestAppmenusExtVM(klass=klass, auto_cleanup=False)
                    self.assertEqual(
                        self.count_menu_calls(ext, vm, events), calls)

    def test_000_appmenus_ext_template_for_dispvms_needs_feature(self):
        vm = TestAppmenusExtVM(
            template_for_dispvms=True,
            appmenus_dispvm=False)

        self.assertUpdateScheduled(
            lambda ext: ext.template_for_dispvms_setter(vm, None),
            False)

        vm.features['appmenus-dispvm'] = '1'
        self.assertUpdateScheduled(
            lambda ext: ext.template_for_dispvms_setter(vm, None),
            True)

    def test_000_appmenus_ext_dispvm_feature_needs_property(self):
        vm = TestAppmenusExtVM(
            template_for_dispvms=False,
            appmenus_dispvm=True)

        self.assertUpdateScheduled(
            lambda ext: ext.on_feature_set_appmenus_dispvm(
                vm, None, 'appmenus-dispvm', '1'),
            False)
        self.assertUpdateScheduled(
            lambda ext: ext.on_feature_del_appmenus_dispvm(
                vm, None, 'appmenus-dispvm'),
            False)

        vm.template_for_dispvms = True
        self.assertUpdateScheduled(
            lambda ext: ext.on_feature_set_appmenus_dispvm(
                vm, None, 'appmenus-dispvm', '1'),
            True)
        self.assertUpdateScheduled(
            lambda ext: ext.on_feature_del_appmenus_dispvm(
                vm, None, 'appmenus-dispvm'),
            True)


    def test_000_templates_dirs(self):
        self.assertEqual(
            self.ext.templates_dirs(self.standalone),
            [os.path.join(self.basedir,
                          self.standalone.name,
                          'apps.templates')]
        )
        self.assertEqual(
            self.ext.templates_dirs(self.template),
            [os.path.join(self.basedir,
                          self.template.name,
                          'apps.templates')]
        )
        self.assertEqual(
            self.ext.templates_dirs(self.appvm),
            [os.path.join(self.basedir,
                          self.appvm.name,
                          'apps.templates'),
             os.path.join(self.basedir,
                          self.template.name,
                          'apps.templates')]
        )

    def test_001_template_icons_dir(self):
        self.assertEqual(
            self.ext.template_icons_dirs(self.standalone),
            [os.path.join(self.basedir,
                          self.standalone.name,
                          'apps.tempicons')]
        )
        self.assertEqual(
            self.ext.template_icons_dirs(self.template),
            [os.path.join(self.basedir,
                          self.template.name,
                          'apps.tempicons')]
        )
        self.assertEqual(
            self.ext.template_icons_dirs(self.appvm),
            [os.path.join(self.basedir,
                          self.appvm.name,
                          'apps.tempicons'),
             os.path.join(self.basedir,
                          self.template.name,
                          'apps.tempicons')]
        )

    def test_002_appmenus_dir(self):
        self.assertEqual(
            self.ext.appmenus_dir(self.standalone),
            os.path.join(self.basedir,
                         self.standalone.name,
                         'apps')
        )
        self.assertEqual(
            self.ext.appmenus_dir(self.template),
            os.path.join(self.basedir,
                         self.template.name,
                         'apps')
        )
        self.assertEqual(
            self.ext.appmenus_dir(self.appvm),
            os.path.join(self.basedir,
                         self.appvm.name,
                         'apps')
        )

    def test_003_icons_dir(self):
        self.assertEqual(
            self.ext.icons_dir(self.standalone),
            os.path.join(self.basedir,
                         self.standalone.name, 'apps.icons')
        )
        self.assertEqual(
            self.ext.icons_dir(self.template),
            os.path.join(self.basedir,
                         self.template.name, 'apps.icons')
        )
        self.assertEqual(
            self.ext.icons_dir(self.appvm),
            os.path.join(self.basedir, self.appvm.name, 'apps.icons')
        )

    def test_005_created_appvm(self):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        appvm = TestVM('test-inst-app',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(appvm)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            f.write(importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes())
        self.ext.appmenus_create(appvm, refresh_cache=False)
        self.ext.appicons_create(appvm)
        evince_path = self._make_desktop_name(appvm, 'evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            new_file_bytes = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop').read_bytes()
            self.assertEqual(
                new_file_bytes.replace(b'%BASEDIR%',
                    qubesappmenus.basedir.encode()),
                f.read()
            )

    def test_006_created_appvm_custom(self):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        appvm = TestVM('test-inst-app',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(appvm)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes()
            f.write(evince_data)
        self.ext.appmenus_create(appvm, refresh_cache=False)
        self.ext.appicons_create(appvm)

        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'xterm.desktop'), 'wb') as f:
            xterm_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/xterm.desktop.template').read_bytes()
            f.write(xterm_data)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes()
            f.write(evince_data.replace(b'Document Viewer', b'Random Viewer'))
        self.ext.appmenus_update(appvm)
        evince_path = self._make_desktop_name(appvm, 'evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop').read_bytes()
            self.assertEqual(
                evince_data
                    .replace(b'%BASEDIR%', qubesappmenus.basedir.encode())
                    .replace(b'Document Viewer', b'Random Viewer'),
                f.read()
            )

        xterm_path = self._make_desktop_name(appvm, 'xterm.desktop')
        self.assertPathExists(xterm_path)
        with open(xterm_path, 'rb') as f:
            xterm_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/xterm.desktop').read_bytes()
            self.assertEqual(xterm_data
                    .replace(b'%BASEDIR%', qubesappmenus.basedir.encode()),
                f.read()
            )

    def test_007_created_dispvm(self):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        appvm = TestVM('test-inst-dvm',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            template_for_dispvms=True,
            label=self.app.labels[1])
        appvm.features['appmenus-dispvm'] = '1'
        self.ext.appmenus_init(appvm)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes()
            f.write(evince_data)
        self.ext.appmenus_create(appvm, refresh_cache=False)
        self.ext.appicons_create(appvm)
        appmenus_dir = self.ext.appmenus_dir(appvm)

        # "Template (disp)" menu
        dirfile_path = os.path.join(appmenus_dir,
            'qubes-vm-directory_test_dinst_ddvm.directory')
        self.assertPathExists(dirfile_path)
        with open(dirfile_path, 'rb') as f:
            content = f.read()
            self.assertIn(b'Name=Template (disp): test-inst-dvm\n', content)
        evince_path = os.path.join(appmenus_dir,
            'org.qubes-os.vm._test_dinst_ddvm.evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            content = f.read()
            self.assertNotIn(b'X-Qubes-NonDispvmExec=', content)
            self.assertIn(b'X-Qubes-DispvmExec=', content)
        settings_path = os.path.join(appmenus_dir,
            'org.qubes-os.qubes-vm-settings._test_dinst_ddvm.desktop')
        self.assertPathExists(settings_path)
        with open(settings_path, 'rb') as f:
            content = f.read()
            self.assertNotIn(b'X-Qubes-NonDispvmExec=', content)
            self.assertNotIn(b'X-Qubes-DispvmExec=', content)
            self.assertIn(b'Exec=qubes-vm-settings', content)

        # "Disposable" menu
        dirfile_path = os.path.join(appmenus_dir,
            'qubes-dispvm-directory_test_dinst_ddvm.directory')
        self.assertPathExists(dirfile_path)
        with open(dirfile_path, 'rb') as f:
            content = f.read()
            self.assertIn(b'Name=Disposable: test-inst-dvm\n', content)
        evince_path = os.path.join(appmenus_dir,
            'org.qubes-os.dispvm._test_dinst_ddvm.evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            content = f.read()
            self.assertIn(b'X-Qubes-NonDispvmExec=', content)
            self.assertNotIn(b'X-Qubes-DispvmExec=', content)

    def test_008_appmenus_update_when_template_for_dispvms_enabled(self):
        """Dispvm menu entries appear after template_for_dispvms is set True.

        Regression test for QubesOS/qubes-issues#9194: setting
        template_for_dispvms on a VM must regenerate menus so the
        "Disposable:" submenu shows up.
        """
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        appvm = TestVM('test-inst-dvm',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            template_for_dispvms=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(appvm)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            f.write(importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes())

        # First create without dispvm — no "Disposable:" directory entry
        self.ext.appmenus_create(appvm, refresh_cache=False)
        appmenus_dir = self.ext.appmenus_dir(appvm)
        dispvm_dir = os.path.join(appmenus_dir,
            'qubes-dispvm-directory_test_dinst_ddvm.directory')
        self.assertPathNotExists(dispvm_dir)

        # Now simulate setting template_for_dispvms=True + appmenus-dispvm
        appvm.template_for_dispvms = True
        appvm.features['appmenus-dispvm'] = '1'
        self.ext.appmenus_create(appvm, refresh_cache=False)

        self.assertPathExists(dispvm_dir)
        dispvm_evince = os.path.join(appmenus_dir,
            'org.qubes-os.dispvm._test_dinst_ddvm.evince.desktop')
        self.assertPathExists(dispvm_evince)

    def test_009_appmenus_update_when_template_for_dispvms_disabled(self):
        """Dispvm menu entries are removed after template_for_dispvms is cleared.

        Regression test for QubesOS/qubes-issues#9194: clearing
        template_for_dispvms must regenerate menus so stale
        "Disposable:" entries are removed.
        """
        tpl = TestVM('test-inst-tpl2',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        appvm = TestVM('test-inst-dvm2',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            template_for_dispvms=True,
            label=self.app.labels[1])
        appvm.features['appmenus-dispvm'] = '1'
        self.ext.appmenus_init(appvm)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            f.write(importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes())

        # First create as dispvm template — "Disposable:" entries should exist
        self.ext.appmenus_create(appvm, refresh_cache=False)
        appmenus_dir = self.ext.appmenus_dir(appvm)
        dispvm_dir = os.path.join(appmenus_dir,
            'qubes-dispvm-directory_test_dinst_ddvm2.directory')
        self.assertPathExists(dispvm_dir)

        # Simulate clearing template_for_dispvms
        appvm.template_for_dispvms = False
        del appvm.features['appmenus-dispvm']
        self.ext.appmenus_create(appvm, refresh_cache=False)

        self.assertPathNotExists(dispvm_dir)
        dispvm_evince = os.path.join(appmenus_dir,
            'org.qubes-os.dispvm._test_dinst_ddvm2.evince.desktop')
        self.assertPathNotExists(dispvm_evince)

    def test_100_get_appmenus(self):
        self.maxDiff = None
        def _run(service, **kwargs):
            class PopenMockup(object):
                pass
            self.assertEqual(service, 'qubes.GetAppmenus')
            p = PopenMockup()
            p.stdout = importlib.resources.files(
                __package__).joinpath('test-data/appmenus.input').open(mode='rb')
            p.wait = lambda: None
            p.returncode = 0
            return p
        vm = TestVM('test-vm', klass='TemplateVM', run_service=_run)
        appmenus = qubesappmenus.receive.get_appmenus(vm)
        expected_appmenus = {
            'org.gnome.Nautilus': {
                'Name': 'Files',
                'Comment': 'Access and organize files',
                'Categories': 'GNOME;GTK;Utility;Core;FileManager;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/org.gnome.Nautilus.desktop',
                'Icon': 'system-file-manager',
            },
            'org.gnome.Weather.Application': {
                'Name': 'Weather',
                'Comment': 'Show weather conditions and forecast',
                'Categories': 'GNOME;GTK;Utility;Core;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/org.gnome.Weather.Application.desktop',
                'Icon': 'org.gnome.Weather.Application',
            },
            'org.gnome.Cheese': {
                'Name': 'Cheese',
                'GenericName': 'Webcam Booth',
                'Comment': 'Take photos and videos with your webcam, with fun graphical effects',
                'Categories': 'GNOME;AudioVideo;Video;Recorder;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/org.gnome.Cheese.desktop',
                'Icon': 'cheese',
            },
            'evince': {
                'Name': 'Document Viewer',
                'Comment': 'View multi-page documents',
                'Categories': 'GNOME;GTK;Office;Viewer;Graphics;2DGraphics;VectorGraphics;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/evince.desktop',
                'Icon': 'evince',
            },
            'xterm': {
                'Name': 'XTerm',
                'GenericName': 'Terminal',
                'Comment': 'standard terminal emulator for the X window system',
                'Categories': 'System;TerminalEmulator;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/xterm.desktop',
                'Icon': 'xterm-color',
                'StartupWMClass': 'XTerm',
            },
        }
        self.assertEqual(expected_appmenus, appmenus)

    def test_110_create_template(self):
        values = {
            'Name': 'Document Viewer',
            'Comment': 'View multi-page documents',
            'Categories': 'GNOME;GTK;Office;Viewer;Graphics;2DGraphics;VectorGraphics;',
            'Exec': 'qubes-desktop-run '
                    '/usr/share/applications/evince.desktop',
            'Icon': 'evince',
            'StartupWMClass': 'Evince',
        }
        expected_template = (
            '[Desktop Entry]\n'
            'Version=1.0\n'
            'Type=Application\n'
            'Terminal=false\n'
            'X-Qubes-VmName=%VMNAME%\n'
            'X-Qubes-AppName=evince\n'
            'Icon=%VMDIR%/apps.icons/evince.png\n'
            'Name=%VMNAME%: Document Viewer\n'
            'StartupWMClass=%VMNAME%:Evince\n'
            'Comment=View multi-page documents\n'
            'Categories=GNOME;GTK;Office;Viewer;Graphics;2DGraphics'
            ';VectorGraphics;X-Qubes-VM;\n'
            'Exec=qvm-run -q -a --service -- %VMNAME% qubes.StartApp+evince\n'
            'X-Qubes-DispvmExec=qvm-run -q -a --service --dispvm=%VMNAME% -- '
            'qubes.StartApp+evince\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'evince.desktop')
            qubesappmenus.receive.create_template(
                path, 'evince', values, False)
            with open(path) as f:
                actual_template = f.read()
            self.assertEqual(actual_template, expected_template)

    def test_111_create_template_legacy(self):
        values = {
            'Name': 'Document Viewer',
            'Comment': 'View multi-page documents',
            'Categories': 'GNOME;GTK;Office;Viewer;Graphics;2DGraphics;VectorGraphics;',
            'Exec': 'qubes-desktop-run '
                    '/usr/share/applications/evince.desktop',
            'Icon': 'evince',
        }
        expected_template = (
            '[Desktop Entry]\n'
            'Version=1.0\n'
            'Type=Application\n'
            'Terminal=false\n'
            'X-Qubes-VmName=%VMNAME%\n'
            'X-Qubes-AppName=evince\n'
            'Icon=%VMDIR%/apps.icons/evince.png\n'
            'Name=%VMNAME%: Document Viewer\n'
            'Comment=View multi-page documents\n'
            'Categories=GNOME;GTK;Office;Viewer;Graphics;2DGraphics'
            ';VectorGraphics;X-Qubes-VM;\n'
            'Exec=qvm-run -q -a %VMNAME% -- \'qubes-desktop-run '
            '/usr/share/applications/evince.desktop\'\n'
            'X-Qubes-DispvmExec=qvm-run -q -a --dispvm=%VMNAME% -- '
            '\'qubes-desktop-run /usr/share/applications/evince.desktop\'\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'evince.desktop')
            qubesappmenus.receive.create_template(
                path, 'evince', values, True)
            with open(path) as f:
                actual_template = f.read()
            self.assertEqual(actual_template, expected_template)

    @unittest.mock.patch('subprocess.check_call')
    def test_120_create_appvm(self, mock_subprocess):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        old_path = os.path.join(self.ext.templates_dirs(tpl)[0],
                                'evince.desktop')
        with open(old_path, 'wb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes()
            f.write(evince_data)
        appvm = TestVM('test-inst-app',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            label=self.app.labels[1])
        appmenus_dir = self.ext.appmenus_dir(appvm)
        self.assertEqual(appmenus_dir, self.basedir + '/test-inst-app/apps')
        self.ext.appmenus_init(appvm)
        os.mkdir(appmenus_dir, mode=0o700)
        self.assertEqual(os.listdir(appmenus_dir),[])
        should_be_deleted = []
        for i in 'desktop', 'directory':
            for j in 'bad', 'org.qubes-os', 'org.qubes-os.vm._':
                bad_path = os.path.join(appmenus_dir, j + '.' + i)
                with open(bad_path, 'wb') as f:
                    f.write(b'not a valid desktop file')
                should_be_deleted.append(bad_path)
        self.ext.appmenus_create(appvm, refresh_cache=False)
        for i in should_be_deleted:
            self.assertPathNotExists(i)
        evince_path = self._make_desktop_name(appvm, 'evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop').read_bytes()
            self.assertEqual(
                evince_data.replace(b'%BASEDIR%',
                                    qubesappmenus.basedir.encode()),
                f.read()
            )

        assert should_be_deleted[0].endswith('.desktop')
        retval = mock_subprocess.mock_calls
        assert len(retval) == 3, f"wrong length of {retval!r}"
        (_,(first_call,),_,), (_,(second_call,),_,), (_,(third_call,),_,), = retval
        self.assertEqual(
            first_call[:3],
            ['xdg-desktop-menu', 'uninstall', '--noupdate'])
        self.assertEqual(sorted(first_call[3:]),
                         sorted((should_be_deleted[3], should_be_deleted[4], should_be_deleted[1], should_be_deleted[0])))
        self.assertEqual(
            second_call[:3],
            ['xdg-desktop-menu', 'uninstall', '--noupdate']),
        self.assertEqual(sorted(second_call[3:]), sorted((should_be_deleted[5], should_be_deleted[2])))
        self.assertEqual(
            third_call[:3],
            ['xdg-desktop-menu', 'install', '--noupdate'])
        prefix = os.path.join(appmenus_dir, 'org.qubes-os.')
        self.maxDiff = None
        new_files = [
            os.path.join(appmenus_dir, 'qubes-vm-directory_test_dinst_dapp.directory'),
            prefix + 'qubes-vm-settings._test_dinst_dapp.desktop',
            prefix + 'vm._test_dinst_dapp.evince.desktop',
            prefix + 'vm._test_dinst_dapp.qubes-start.desktop',
        ]
        self.assertEqual(third_call[3], new_files[0])
        self.assertEqual(set(third_call[4:]), set(new_files[1:]))
        self.assertEqual(sorted(os.listdir(appmenus_dir)),
                         sorted(os.path.basename(i) for i in new_files))

    @unittest.mock.patch('subprocess.check_call')
    def test_121_create_appvm_with_whitelist(self, mock_subprocess):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        with open(os.path.join(self.ext.templates_dirs(tpl)[0],
                'evince.desktop'), 'wb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes()
            f.write(evince_data)
        with open(os.path.join(self.basedir,
                               tpl.name,
                               'vm-whitelisted-appmenus.list'), 'wb') as f:
            f.write(b'evince.desktop\n')
        appvm = TestVM('test-inst-app',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(appvm)
        self.ext.appmenus_create(appvm, refresh_cache=False)
        evince_path = self._make_desktop_name(appvm, 'evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop').read_bytes()
            self.assertEqual(
                evince_data.replace(b'%BASEDIR%',
                                    qubesappmenus.basedir.encode()),
                f.read()
            )

        mock_subprocess.assert_called_once()
        args = mock_subprocess.call_args[0][0]
        self.assertEqual(
            args[:3],
            ['xdg-desktop-menu', 'install', '--noupdate'])
        prefix = self.basedir + '/test-inst-app/apps/org.qubes-os.'
        self.maxDiff = None
        self.assertEqual(sorted(args[3:]), sorted([
            self.basedir + '/test-inst-app/apps/qubes-vm-directory_test_dinst_dapp.directory',
            prefix + 'vm._test_dinst_dapp.evince.desktop',
            prefix + 'vm._test_dinst_dapp.qubes-start.desktop',
            prefix + 'qubes-vm-settings._test_dinst_dapp.desktop',
        ]))

    def test_130_process_appmenus_templates(self):
        def _run(service, **kwargs):
            class PopenMockup(object):
                pass
            self.assertEqual(service, 'qubes.GetImageRGBA')
            p = PopenMockup()
            p.stdin = unittest.mock.Mock()
            p.stdout = io.BytesIO(b'1 1\nxxxx')
            p.wait = lambda: None
            p.returncode = 0
            return p
        self.appvm.virt_mode = 'pvh'
        self.appvm.run_service = _run
        self.appvm.log = unittest.mock.Mock()
        self.appvm.log.warning = print
        appmenus = {
            'org.gnome.Cheese': {
                'Name': 'Cheese',
                'GenericName': 'Webcam Booth',
                'Comment': 'Take photos and videos with your webcam, with fun graphical effects',
                'Categories': 'GNOME;AudioVideo;Video;Recorder;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/org.gnome.Cheese.desktop',
                'Icon': 'cheese',
            },
            'evince': {
                'Name': 'Document Viewer',
                'Comment': 'View multi-page documents',
                'Categories': 'GNOME;GTK;Office;Viewer;Graphics;2DGraphics;VectorGraphics;',
                'Exec': 'qubes-desktop-run '
                        '/usr/share/applications/evince.desktop',
                'Icon': 'evince',
            },
        }

        # function under test
        qubesappmenus.receive.process_appmenus_templates(self.ext,
            self.appvm, appmenus)

        evince_path = os.path.join(
            self.ext.templates_dirs(self.appvm)[0],
            'evince.desktop')
        self.assertPathExists(evince_path)
        with open(evince_path, 'rb') as f:
            evince_data = importlib.resources.files(
                __package__).joinpath(
                'test-data/evince.desktop.template').read_bytes()
            self.assertEqual(
                evince_data,
                f.read()
            )
        self.assertCountEqual(self.appvm.log.mock_calls, [
            ('info', ('Creating org.gnome.Cheese',), {}),
            ('info', ('Creating evince',), {}),
        ])

    @unittest.mock.patch('subprocess.check_call')
    def test_131_set_get_default_whitelist(self, mock_subprocess):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)

        whitelist = ['evince.desktop', 'xterm.desktop']

        self.ext.set_default_whitelist(tpl, whitelist)
        self.assertEqual(whitelist, self.ext.get_default_whitelist(tpl))

    @unittest.mock.patch('qubesappmenus.Appmenus')
    def test_132_get_available_does_not_require_unstable_flag(
            self, appmenus_cls):
        vm = TestVM('test-inst-vm', klass='AppVM',
            label=self.app.labels[1])
        self.app.domains[vm.name] = vm
        appmenus_cls.return_value.get_available.return_value = [
            ('xterm.desktop', 'XTerm')]

        with unittest.mock.patch('sys.stdout', new_callable=io.StringIO) \
                as stdout:
            qubesappmenus.main(
                ['--force-root', '--get-available', vm.name], app=self.app)

        appmenus_cls.return_value.get_available.assert_called_once_with(vm)
        self.assertEqual(stdout.getvalue(), 'xterm.desktop - XTerm\n')

    @unittest.mock.patch('qubesappmenus.Appmenus')
    def test_133_unstable_flag_is_ignored(self, appmenus_cls):
        vm = TestVM('test-inst-vm', klass='AppVM',
            label=self.app.labels[1])
        self.app.domains[vm.name] = vm
        appmenus_cls.return_value.get_available.return_value = [
            ('xterm.desktop', 'XTerm')]

        with unittest.mock.patch('sys.stdout', new_callable=io.StringIO) \
                as stdout, \
             unittest.mock.patch('sys.stderr', new_callable=io.StringIO) \
                as stderr:
            qubesappmenus.main(
                ['--force-root', '--get-available',
                 '--i-understand-format-is-unstable', vm.name],
                app=self.app)

        appmenus_cls.return_value.get_available.assert_called_once_with(vm)
        self.assertEqual(stdout.getvalue(), 'xterm.desktop - XTerm\n')
        self.assertIn('deprecated', stderr.getvalue())


    @unittest.mock.patch('subprocess.check_call')
    def test_140_remove_cleans_menu_files(self, mock_subprocess):
        tpl = TestVM('test-inst-tpl',
            klass='TemplateVM',
            virt_mode='pvh',
            updateable=True,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(tpl)
        appvm = TestVM('test-inst-app',
            klass='AppVM',
            template=tpl,
            virt_mode='pvh',
            updateable=False,
            provides_network=False,
            label=self.app.labels[1])
        self.ext.appmenus_init(appvm)
        self.ext.appmenus_create(appvm, refresh_cache=False)

        config_dir = tempfile.mkdtemp()
        try:
            menus_dir = os.path.join(config_dir, 'menus', 'applications-merged')
            os.makedirs(menus_dir)
            escaped = qubesappmenus.vm_name_escape(appvm.name)
            # current-format .menu file
            menu_file = os.path.join(menus_dir,
                'user-qubes-vm-directory' + escaped + '.menu')
            # old-format .menu file (pre-escaping)
            old_menu_file = os.path.join(menus_dir,
                'user-qubes-vm-directory-' + appvm.name + '.menu')
            for path in (menu_file, old_menu_file):
                with open(path, 'w', encoding='utf-8') as f:
                    f.write('<Menu/>\n')

            with unittest.mock.patch('xdg.BaseDirectory.xdg_config_home',
                                     config_dir):
                self.ext.appmenus_remove(appvm, refresh_cache=False)

            self.assertPathNotExists(menu_file)
            self.assertPathNotExists(old_menu_file)
        finally:
            shutil.rmtree(config_dir)

    def test_141_remove_menu_files_missing_dir(self):
        config_dir = tempfile.mkdtemp()
        try:
            menus_dir = os.path.join(config_dir, 'menus', 'applications-merged')
            with unittest.mock.patch('xdg.BaseDirectory.xdg_config_home',
                                     config_dir), \
                 unittest.mock.patch('os.unlink') as mock_unlink:
                # Missing applications-merged directory should be ignored.
                qubesappmenus.Appmenus._remove_menu_files('test-vm')
                mock_unlink.assert_not_called()
            self.assertFalse(os.path.exists(menus_dir))
        finally:
            shutil.rmtree(config_dir)


def list_tests():
    return (TC_00_Appmenus,)

if __name__ == '__main__':
    unittest.main()
