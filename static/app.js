async function loadApplication() {
  const statusElement = document.querySelector("#status");
  const carsElement = document.querySelector("#cars");

  try {
    const statusResponse = await fetch("/api/status");
    const status = await statusResponse.json();
    statusElement.textContent = `Status: ${status.status}`;

    const carsResponse = await fetch("/api/cars");
    const cars = await carsResponse.json();
    carsElement.replaceChildren(
      ...cars.map((car) => {
        const item = document.createElement("li");
        item.textContent = `${car.name} (${car.category})`;
        return item;
      }),
    );
  } catch (error) {
    statusElement.textContent = "Unable to load the service.";
  }
}

loadApplication();
