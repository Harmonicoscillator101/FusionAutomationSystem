import unittest

from backend.energy import sites
from backend.energy.sites import STATIONS, station_by_id


class RecirculatingPowerTest(unittest.TestCase):
    """装置能量输入接口：按运行阶段扣减回环功率。"""

    def setUp(self) -> None:
        self.chengdu = station_by_id('station-03')

    def test_design_phase_matches_legacy_fraction(self) -> None:
        gross = {'stellarator-01': 5.0}
        net = sites.station_net_mw(self.chengdu, gross, {'stellarator-01': 'flat_top'})
        self.assertAlmostEqual(net, round(5.0 * self.chengdu.net_fraction, 3), places=3)

    def test_missing_phase_is_design_phase(self) -> None:
        gross = {'stellarator-01': 5.0}
        self.assertAlmostEqual(
            sites.station_net_mw(self.chengdu, gross),
            sites.station_net_mw(self.chengdu, gross, {'stellarator-01': 'flat_top'}),
            places=6,
        )

    def test_ramp_up_draws_more_than_flat_top(self) -> None:
        gross = {'stellarator-01': 5.0}
        flat = sites.station_net_mw(self.chengdu, gross, {'stellarator-01': 'flat_top'})
        ramp = sites.station_net_mw(self.chengdu, gross, {'stellarator-01': 'ramp_up'})
        self.assertLess(ramp, flat)

    def test_standby_exports_more_than_flat_top(self) -> None:
        gross = {'stellarator-01': 5.0}
        flat = sites.station_net_mw(self.chengdu, gross, {'stellarator-01': 'flat_top'})
        idle = sites.station_net_mw(self.chengdu, gross, {'stellarator-01': 'idle'})
        self.assertGreater(idle, flat)
        self.assertLess(idle, 5.0)

    def test_aux_is_never_negative_and_zero_on_trip(self) -> None:
        self.assertEqual(sites.station_aux_mw(self.chengdu, {'stellarator-01': 0.0}), 0.0)
        positive = sites.station_aux_mw(self.chengdu, {'stellarator-01': 5.0}, {'stellarator-01': 'flat_top'})
        self.assertGreater(positive, 0.0)
        self.assertLess(positive, 5.0 * 0.5)

    def test_fraction_is_clamped(self) -> None:
        self.assertLessEqual(sites.device_recirc_fraction('tokamak-01', 'ramp_up'), 0.5)
        self.assertEqual(sites.device_recirc_fraction('unknown-device', 'complete'), 0.0)

    def test_aux_below_station_deduction(self) -> None:
        """回环比例必须小于 1 − net_fraction，否则与既有权重冲突。"""

        for station in STATIONS:
            for device_id in station.devices:
                self.assertLessEqual(
                    sites.device_recirc_fraction(device_id, 'flat_top'),
                    1.0 - station.net_fraction + 1e-9,
                )

    def test_network_snapshot_reports_aux_and_phase(self) -> None:
        snapshot = sites.network_snapshot(
            {'stellarator-01': 5.0}, (self.chengdu,), {'stellarator-01': 'ramp_up'}
        )
        row = snapshot['stations'][0]
        self.assertEqual(row['phase'], 'ramp_up')
        self.assertGreater(row['aux_mw'], 0.0)
        self.assertLess(row['net_mw'], 5.0)
        self.assertGreaterEqual(snapshot['totals']['aux_mw'], row['aux_mw'])


if __name__ == '__main__':
    unittest.main()