
from backend.logger import logged_tool


@logged_tool("testCarAvailability")
def check_availability(location):
    return {
        "availableCars": 5,
        "location": location
    }


result = check_availability(
    "Hyderabad",
    _session_id="SESSION-001",
    _customer_id="CUSTOMER-001"
)

print(result)
print("Logger test completed!")
