#!/usr/bin/env python3

import argparse
import asyncio
import dataclasses
import datetime
import os
import statistics
from dataclasses import asdict, dataclass
from io import BufferedReader
from os.path import expanduser

import ftputil
import holidays
import python_weather
import requests
from ftputil.file import FTPFile
from pydantic import JsonValue
from python_weather.forecast import Forecast

debug: bool


def telegram_bot_sendphoto(
    photo: FTPFile | BufferedReader,
    chat_id: str,
    caption: str | None = None,
    disable_notification: bool = True,
    message_thread_id: str | None = None,
) -> JsonValue:
    # curl -F photo=@"./image.jpg" https://api.telegram.org/bot$token/sendPhoto?chat_id=$chat_id

    home = expanduser("~")
    with open(f"{home}/Documents/erinner_bot/TOKEN") as f:
        bot_token = f.read()
    if not bot_token:
        raise RuntimeError("No bot token found")

    files: dict[str, bytes] = {"photo": photo.read()}
    data = {
        "chat_id": chat_id,
        "disable_notification": disable_notification,
        "parse_mode": "MarkdownV2",
    }
    if caption is not None:
        escape_chars = ["_", "*", "[", "]", "(", ")", "~", ">", "#", "+", "-", "=", "|", "{", "}", ".", "!"]  # not including "`", which I use to format as code
        for char in escape_chars:
            caption = caption.replace(char, f"\\{char}")
        data["caption"] = caption
    if message_thread_id is not None:
        data["message_thread_id"] = message_thread_id

    url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
    response = requests.post(url, files=files, data=data)
    if debug:
        print(type(response), response)
    response_json: JsonValue = response.json()
    return response_json


def replace_minus_sign(text: str) -> str:
    """Replace ASCII dash with Unicode minus sign for negative numbers."""
    return text.replace("-", "−")


def read_string_from_file(file_path: str) -> str | None:
    try:
        with open(file_path) as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def check_if_latest_file_is_already_sent(latest_filename: str) -> bool:
    last_filename = read_string_from_file("latest_filename")

    return latest_filename == last_filename


def set_filename_sent(latest_filename: str) -> None:
    with open("latest_filename", "w") as f:
        f.write(latest_filename)


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="send photo of snow")
    parser.add_argument("-d", help="enable debug mode", default=False, action="store_true")

    args = parser.parse_args()

    global debug
    debug = args.d

    return args


@dataclass
class weather_data:
    temperature: float | None = None
    description: str | None = None
    kind: str | None = None

    def __setitem__(self, key: str, value: object) -> None:
        if key not in [field.name for field in dataclasses.fields(self)]:
            raise KeyError(f"Invalid key: {key}")
        setattr(self, key, value)


def get_forecasts() -> dict[datetime.datetime, weather_data]:
    try:
        weather_metric, weather_metric_converted = asyncio.run(getweather(str(read_string_from_file("location"))))
    except Exception as e:
        print(f"Error occurred while fetching weather: {e}")
        raise RuntimeError("Could not get weather") from e

    # get the weather forecast for a few days
    forecasts: dict[datetime.datetime, weather_data] = {}
    for weather in [weather_metric, weather_metric_converted]:
        for daily in weather:
            day_date: datetime.date = daily.date
            for hourly in daily:
                forecast_datetime = datetime.datetime(day_date.year, day_date.month, day_date.day, hourly.time.hour, hourly.time.minute)
                forecast_new: weather_data = weather_data(temperature=float(hourly.temperature), description=str(hourly.description), kind=str(hourly.kind))
                forecast = forecasts.setdefault(forecast_datetime, weather_data())
                for key, value in asdict(forecast_new).items():
                    old_value = asdict(forecast).get(key)
                    if old_value is None or old_value == value:
                        forecast[key] = value
                    else:
                        if type(old_value) is float and type(value) is float:
                            # average new value with old value
                            forecast[key] = (
                                old_value
                                * 0.28  # 0.28 is experimentally confirmed by spreadsheet converting rounded c and f back to c and minimizing median and average error
                                + value * 0.72
                            )
                        else:
                            forecast[key] = f"{old_value}, {value}"
    return forecasts


def convert_f_to_c(temp_in_fahrenheit: float) -> float:
    return (float(temp_in_fahrenheit) - 32) * 5 / 9


async def getweather(city_name: str) -> tuple[Forecast, Forecast]:
    client: python_weather.Client
    async with python_weather.Client(unit=python_weather.IMPERIAL) as client:
        # fetch a weather forecast from a city
        weather_imperial = await client.get(city_name)

    async with python_weather.Client(unit=python_weather.METRIC) as client:
        # fetch a weather forecast from a city
        weather_metric = await client.get(city_name)

    for daily in weather_imperial:
        for hourly in daily:
            hourly.temperature = convert_f_to_c(hourly.temperature)  # type: ignore

    return weather_metric, weather_imperial


def skip_image_sending(now: datetime.datetime, is_holiday: bool, last_modified_delta: datetime.timedelta) -> bool:
    now_hour_float = now.hour + now.minute / 60
    if now_hour_float <= 6.2 and not is_holiday or now_hour_float <= 7.2 and is_holiday:
        # print("don't send images during the night/morning")
        return True

    if (now_hour_float >= 7.5 and not is_holiday or now_hour_float >= 9.5 and is_holiday) and last_modified_delta < datetime.timedelta(hours=3):
        # print("don't send frequent images during the day")
        return True

    return now_hour_float >= 19.4  # don't send images during the night


def main() -> None:
    parse_arguments()
    global debug

    forecasts = get_forecasts()

    now = datetime.datetime.now()

    temps: list[float] = []
    description_and_kind: list[str] = []
    dt: datetime.datetime
    for dt, value in forecasts.items():
        value_dict = asdict(value)
        delta_hours = (dt - now).total_seconds() / 60 / 60
        if -7.5 <= delta_hours <= 7.5:  # not too old, not too far in the future
            temps.append(value_dict["temperature"])

            desc = value.description or ""
            kind = value.kind or ""
            if kind.lower() != desc.lower():
                desc += f" ({kind})"

            formatted_line = f"{dt.time().hour:02}:{dt.time().minute:02}{value_dict['temperature']: >-6.2f} °C  {desc}"
            description_and_kind.append(replace_minus_sign(formatted_line))

    temp_median = statistics.median(temps)
    temp_mean = statistics.mean(temps)
    temp_min = min(temps)
    temp_max = max(temps)
    temp_range = temp_max - temp_min
    temp_deviation = statistics.stdev(temps)
    list_of_temps = "\n".join(description_and_kind)
    caption_line = f"min={temp_min:.2f} med={temp_median:.2f} avg={temp_mean:.2f} max={temp_max:.2f} rge={temp_range:.2f} dev={temp_deviation:.2f}\n`{list_of_temps}`"
    caption = replace_minus_sign(caption_line)
    print(caption)

    # get time last modified of file "latest_filename"
    try:
        last_modified = datetime.datetime.fromtimestamp(os.path.getmtime("latest_filename"))
    except FileNotFoundError:
        last_modified = datetime.datetime.fromtimestamp(0)
    last_modified_delta = now - last_modified
    if last_modified_delta.total_seconds() < 60 * 30:
        print("last sent was modified less than n minutes ago")
        return

    weekday = now.weekday()  # Monday == 0 ... Sunday == 6
    holidays_de_be = holidays.country_holidays("DE", subdiv="BE")
    is_holiday = weekday == 6 or now.date() in holidays_de_be

    if skip_image_sending(now, is_holiday, last_modified_delta):
        return

    if temp_min > 3:
        print("probably no snow if temperature is entirely above n °C")
        return

    home = expanduser("~")
    with open(f"{home}/Documents/erinner_bot/server-mail.id") as f:
        chat_id = f.read()

    user = read_string_from_file("user")
    passwd = read_string_from_file("passwd")
    with ftputil.FTPHost("pt-frohnau.local", user, passwd, encoding="utf-8") as ftp:
        ftp.chdir("kamera")

        files_list = [os.fsdecode(filename) for filename in ftp.listdir(".")]
        files_list = [elem for elem in files_list if elem.endswith(".jpg")]  # remove non *.jpg files
        files_list = sorted(files_list)  # sort files by filename (by time taken)

        latest_filename = files_list[-1]
        if check_if_latest_file_is_already_sent(latest_filename):
            print("latest file already sent")
            return

        caption += "\n" + latest_filename
        photo = ftp.open(latest_filename, "rb")
        if photo is None:
            raise RuntimeError(f"FTP returned no file for {latest_filename!r}")
        with photo:
            response = telegram_bot_sendphoto(photo=photo, chat_id=chat_id, message_thread_id="4738", caption=caption)
            if isinstance(response, dict) and response["ok"]:
                set_filename_sent(latest_filename)
            else:
                print(f"Error sending photo/message: {response}")
            if debug:
                print(response)


if __name__ == "__main__":
    main()
