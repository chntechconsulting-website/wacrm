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
from routers.doocti import push_doocti_call_log

DID = "07969659985"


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
            User(id=5, username="chnm031", hashed_password="x", role="SALES_EXECUTIVE",
                 department="SALES", is_active=True),
            User(id=6, username="chnm023", hashed_password="x", role="SALES_EXECUTIVE",
                 department="SALES", is_active=True),
        ])
        db.add_all([
            Employee(id=1, user_id=1, name="System Administrator", email="admin@test.local",
                     username="admin", role="ADMIN", department="ADMINISTRATION", status="ACTIVE"),
            Employee(id=4, user_id=4, name="Gowtham R", email="gowtham@test.local",
                     username="chnm030", role="SALES_MANAGER", department="SALES",
                     status="ACTIVE", manager_id=1),
            Employee(id=5, user_id=5, name="Ketziah kanagaraj", email="ketziah@test.local",
                     username="chnm031", role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
            Employee(id=6, user_id=6, name="Shalini Arjunan", email="shalini@test.local",
                     username="chnm023", role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
            # Second employee with a similar name, used to prove that an
            # ambiguous agent-name match must stay unassigned.
            Employee(id=7, user_id=None, name="Shalini Raman", email="shalini.r@test.local",
                     username="chnm024", role="SALES_EXECUTIVE", department="SALES",
                     status="ACTIVE", manager_id=4),
        ])

        extension_mapping = {
            "1282": {"employee_id": 1, "username": "admin", "name": "System Administrator"},
            "1283": {"employee_id": 5, "username": "chnm031", "name": "Ketziah kanagaraj"},
            "1286": {"employee_id": 6, "username": "chnm023", "name": "Shalini Arjunan"},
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


if __name__ == "__main__":
    unittest.main()
