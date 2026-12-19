import os
import sys
import tempfile
import unittest
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401 - register every model/table for create_all
from models.call_log import CallLog
from models.employee import Employee
from models.integration import IntegrationConfig
from models.lead import Lead
from models.user import User
from routers.doocti import push_doocti_call_log, resolve_employee_for_call

DID = "07969659985"
DHARSHINI_DID = "07969671856"
SHALINI_DID = "07969671857"


class MockRequest:
    def __init__(self, data=None, method="POST", client_host="127.0.0.1", headers=None):
        self._data = data or {}
        self.method = method
        self.client = type("Client", (), {"host": client_host})
        self.headers = headers or {"content-type": "application/json"}
        self.query_params = {}

    async def json(self):
        return self._data

    async def form(self):
        return self._data


class DooctiCallOwnershipTest(unittest.TestCase):
    """DooCTI call ownership must follow the receiving station, never a lead."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "doocti_call_ownership_test.db")
        cls.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine)

        db = cls.Session()
        db.add_all([
            User(id=1, username="admin", hashed_password="x", role="ADMIN",
                 department="ADMINISTRATION", is_active=True),
            User(id=4, username="chnm030", hashed_password="x", role="SALES_MANAGER",
                 department="SALES", is_active=True),
            User(id=5, username="itsales@chnindia.com", hashed_password="x", role="SALES_EXECUTIVE",
                 department="SALES", is_active=True),
            User(id=6, username="chnm023", hashed_password="x", role="SALES_EXECUTIVE",
                 department="SALES", is_active=True),
            User(id=19, username="dharshini@wahrms.com", hashed_password="x", role="SALES_EXECUTIVE",
                 department="SALES", is_active=True),
        ])
        db.add_all([
            Employee(id=1, user_id=1, name="System Administrator", email="admin@test.local",
                     username="admin", role="ADMIN", department="ADMINISTRATION", status="ACTIVE"),
            Employee(id=4, user_id=4, name="Gowtham R", email="gowtham@test.local",
                     username="chnm030", role="SALES_MANAGER", department="SALES",
                     status="ACTIVE", manager_id=1),
            Employee(id=5, user_id=5, name="Ketziah kanagaraj", email="itsales@chnindia.com",
                     username="itsales@chnindia.com", phone="9943985063",
                     role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
            Employee(id=6, user_id=6, name="Shalini Arjunan", email="shalini@test.local",
                     username="chnm023", role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
            Employee(id=19, user_id=19, name="Dharshini", email="dharshini@wahrms.com",
                     username="dharshini@wahrms.com", phone="9789670255",
                     role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
            # Second employee with a similar name, used to prove that an
            # ambiguous agent-name match must stay unassigned.
            Employee(id=7, user_id=None, name="Shalini Raman", email="shalini.r@test.local",
                     username="chnm024", role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
        ])

        extension_mapping = {
            "1282": {
                "employee_id": 1, "username": "admin", "name": "System Administrator",
                "did_number": "07969671855",
            },
            "1283": {
                "employee_id": 19, "username": "dharshini@wahrms.com", "name": "Dharshini",
                "did_number": DHARSHINI_DID,
            },
            "1286": {
                "employee_id": 6, "username": "chnm023", "name": "Shalini Arjunan",
                "did_number": SHALINI_DID,
            },
        }
        db.add(IntegrationConfig(
            integration_type="IVR",
            status="CONNECTED",
            config_data=json.dumps({
                "provider": "DOOCTI",
                "did_numbers": [DID],
                "admin_extension": "1282",
                "agent_extensions": ["1283", "1286"],
                "extension_mapping": extension_mapping,
                "provider_station_mapping": {
                    "113": 19,
                    "114": 6,
                },
                # Fail fast instead of reaching Oracle from unit tests.
                "recording_base_url": "http://127.0.0.1:9/doocti",
            }),
        ))
        db.commit()
        db.close()

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def setUp(self):
        self.db = self.Session()

    def tearDown(self):
        self.db.query(CallLog).delete()
        self.db.query(Lead).delete()
        self.db.commit()
        self.db.close()

    # ------------------------------------------------------------------ helpers
    def _lead(self, phone, assigned_to):
        lead = Lead(
            name=f"Lead {phone}",
            phone=phone,
            source="DOOCTI",
            status="NEW LEAD",
            assigned_to=assigned_to,
        )
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def _push(self, payload):
        import asyncio
        return asyncio.run(push_doocti_call_log(MockRequest(payload), self.db))

    def _log(self, call_id):
        return self.db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    # -------------------------------------------------------------------- tests
    def test_inbound_station_assigns_receiver_not_lead_owner(self):
        lead = self._lead("9880466654", assigned_to=4)
        call_id = "test_owner_inbound_station_shalini"

        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466654",
            "destination": DID,
            "station": "1286",
            "status": "RINGING",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertEqual(log.call_direction, "INBOUND")
        self.assertEqual(log.employee_id, 6)
        self.assertNotEqual(log.employee_id, 4)
        self.assertEqual(log.lead_id, lead.id)

    def test_inbound_without_station_or_agent_stays_unassigned(self):
        self._lead("9880466655", assigned_to=4)
        call_id = "test_owner_inbound_unidentified"

        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466655",
            "destination": DID,
            "status": "FAILED",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertEqual(log.call_direction, "INBOUND")
        self.assertIsNone(log.employee_id)

    def test_station_wins_over_explicit_employee_id(self):
        call_id = "test_owner_station_beats_explicit"
        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466656",
            "destination": DID,
            "station": "1286",
            "employee_id": 4,
            "status": "RINGING",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertEqual(log.employee_id, 6)

    def test_failed_event_cannot_steal_existing_owner(self):
        call_id = "test_owner_no_steal_on_failed"
        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466657",
            "destination": DID,
            "station": "1286",
            "status": "RINGING",
        })
        self.assertEqual(self._log(call_id).employee_id, 6)

        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466657",
            "destination": DID,
            "station": "1282",
            "employee_id": 1,
            "status": "FAILED",
        })

        self.assertEqual(self._log(call_id).employee_id, 6)

    def test_answered_transfer_reassigns_owner(self):
        call_id = "test_owner_answered_transfer"
        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466658",
            "destination": DID,
            "station": "1286",
            "status": "RINGING",
        })
        self.assertEqual(self._log(call_id).employee_id, 6)

        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466658",
            "destination": DID,
            "station": "1282",
            "status": "ANSWERED",
            "duration": 45,
        })

        log = self._log(call_id)
        self.assertEqual(log.employee_id, 1)

    def test_ambiguous_agent_name_does_not_guess_owner(self):
        call_id = "test_owner_ambiguous_agent_name"
        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466659",
            "destination": DID,
            "agent": "Shalini",
            "status": "FAILED",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertIsNone(log.employee_id)

    def test_outbound_lead_owner_fallback_is_unchanged(self):
        lead = self._lead("9880466660", assigned_to=4)
        call_id = "test_owner_outbound_lead_fallback"

        self._push({
            "uniqueid": call_id,
            "phone_number": "9880466660",
            "status": "ANSWERED",
            "duration": 30,
            "call_direction": "OUTBOUND",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertEqual(log.call_direction, "OUTBOUND")
        self.assertEqual(log.employee_id, 4)
        self.assertEqual(log.lead_id, lead.id)

    def test_configured_did_precedes_shared_login_fallback(self):
        self.assertEqual(
            resolve_employee_for_call(
                self.db,
                station="113",
                agent_name="itsales@chnindia.com",
                did_number="7969671856",
            ),
            19,
        )
        self.assertEqual(
            resolve_employee_for_call(
                self.db,
                station="114",
                agent_name="sales@chnindia.com",
                did_number="7969671857",
            ),
            6,
        )

    def test_ambiguous_configured_did_stays_unresolved(self):
        ambiguous_map = {
            "1282": {"employee_id": 1, "did_number": "07969671855"},
            "1286": {"employee_id": 6, "did_number": "7969671855"},
        }
        self.assertIsNone(
            resolve_employee_for_call(
                self.db,
                station="113",
                agent_name="itsales@chnindia.com",
                did_number="7969671855",
                extension_map=ambiguous_map,
            )
        )

    def test_provider_cdr_did_update_keeps_dharshini_ownership(self):
        call_id = "test_owner_provider_cdr_dharshini"
        phone = "9500438058"
        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "station": "1283",
            "agent": "Dharshini",
            "status": "RINGING",
        })
        self.assertEqual(self._log(call_id).employee_id, 19)

        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "agent": {"identity": "user", "value": "itsales@chnindia.com"},
            "station": "113",
            "did_number": "7969671856",
            "status": "Answered",
            "duration": 15,
            "call_direction": "OUTBOUND",
        })

        log = self._log(call_id)
        self.assertEqual(log.employee_id, 19)
        self.assertIn("Station: 113", log.notes)

    def test_unmapped_shared_identity_cannot_steal_existing_owner(self):
        call_id = "test_owner_unmapped_shared_identity"
        phone = "9500438059"
        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "station": "1283",
            "status": "RINGING",
        })
        self.assertEqual(self._log(call_id).employee_id, 19)

        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "agent": {"identity": "user", "value": "itsales@chnindia.com"},
            "station": "113",
            "status": "Answered",
            "duration": 25,
            "call_direction": "OUTBOUND",
        })

        self.assertEqual(self._log(call_id).employee_id, 19)

    def test_failed_provider_cdr_ring_duration_cannot_steal_owner(self):
        call_id = "test_owner_failed_ring_duration"
        phone = "9500438060"
        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "station": "1283",
            "status": "RINGING",
        })
        self.assertEqual(self._log(call_id).employee_id, 19)

        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "station": "1282",
            "did_number": "7969671855",
            "status": "Failed",
            "duration": 22,
            "call_direction": "OUTBOUND",
        })

        self.assertEqual(self._log(call_id).employee_id, 19)

    def test_direct_provider_station_on_main_did_assigns_dharshini(self):
        call_id = "test_owner_direct_station_113_main_did"
        self._push({
            "uniqueid": call_id,
            "phone_number": "7530071145",
            "station": "113",
            "destination": DID,
            "agent": {"identity": "user", "value": "itsales@chnindia.com"},
            "did_number": "7969659985",
            "status": "Answered",
            "duration": 12,
            "call_direction": "INBOUND",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertEqual(log.call_direction, "INBOUND")
        self.assertEqual(log.employee_id, 19)
        self.assertNotEqual(log.employee_id, 5)

    def test_direct_provider_station_on_main_did_assigns_shalini(self):
        call_id = "test_owner_direct_station_114_main_did"
        self._push({
            "uniqueid": call_id,
            "phone_number": "7530071146",
            "station": "114",
            "destination": DID,
            "agent": {"identity": "user", "value": "sales@chnindia.com"},
            "did_number": "7969659985",
            "status": "Answered",
            "duration": 15,
            "call_direction": "OUTBOUND",
        })

        log = self._log(call_id)
        self.assertIsNotNone(log)
        self.assertEqual(log.employee_id, 6)
        self.assertNotEqual(log.employee_id, 5)

    def test_provider_station_alias_without_did_assigns_owner(self):
        self.assertEqual(
            resolve_employee_for_call(
                self.db,
                station="113",
                agent_name="itsales@chnindia.com",
            ),
            19,
        )
        self.assertEqual(
            resolve_employee_for_call(
                self.db,
                station="114",
                agent_name="sales@chnindia.com",
            ),
            6,
        )

    def test_assigned_did_precedes_provider_station_alias(self):
        self.assertEqual(
            resolve_employee_for_call(
                self.db,
                station="114",
                agent_name="sales@chnindia.com",
                did_number="07969671855",
            ),
            1,
        )

    def test_direct_provider_station_update_keeps_dharshini_ownership(self):
        call_id = "test_owner_direct_station_113_update"
        phone = "7530071147"
        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "station": "113",
            "destination": DID,
            "did_number": "7969659985",
            "agent": {"identity": "user", "value": "itsales@chnindia.com"},
            "status": "Answered",
            "duration": 8,
            "call_direction": "INBOUND",
        })
        self.assertEqual(self._log(call_id).employee_id, 19)

        self._push({
            "uniqueid": call_id,
            "phone_number": phone,
            "station": "113",
            "agent": {"identity": "user", "value": "itsales@chnindia.com"},
            "did_number": "7969659985",
            "status": "Answered",
            "duration": 20,
            "call_direction": "OUTBOUND",
        })
        self.assertEqual(self._log(call_id).employee_id, 19)


if __name__ == "__main__":
    unittest.main()
