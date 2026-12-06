// SPDX-License-Identifier: MPL-2.0

mod app;

fn main() -> cosmic::iced::Result {
    cosmic::applet::run::<app::AppModel>(())
}

